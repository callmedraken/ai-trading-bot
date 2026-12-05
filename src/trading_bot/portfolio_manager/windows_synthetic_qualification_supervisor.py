"""Parent-owned, one-shot synthetic Windows containment qualification.

The native boundary is injected. Importing this module creates no process or
network connection. A caller must explicitly supply the Win32 adapter.
"""
# ruff: noqa: E501

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol

from trading_bot.portfolio_manager.qualification_attempt import (
    PM2AMetadataLoopbackCleanupStatus,
    PMOperationalNativeSyntheticPreparation,
    PMOperationalNativeSyntheticResult,
    create_pm_operational_native_synthetic_worker_claim,
    persist_pm_operational_native_synthetic_outcome,
    pm_operational_native_synthetic_source_is_current,
    prepare_pm_operational_native_synthetic_attempt,
    prepare_pm_operational_native_synthetic_cold_source,
)
from trading_bot.portfolio_manager.synthetic_native_qualification_protocol import (
    SyntheticLoopbackEndpoint,
    SyntheticNativeProtocolError,
    SyntheticNativeWorkerReply,
    SyntheticNativeWorkerRequest,
    classify_synthetic_worker_exit_code,
    encode_synthetic_native_request,
)
from trading_bot.portfolio_manager.windows_metadata_native import (
    NATIVE_FAILURE_STAGES,
    NativeTcpRow,
    WindowsMetadataNativeError,
    WindowsPythonRuntimeIdentity,
)

PREPARATION_TOTAL_NS = 120_000_000_000
TOTAL_NS = 60_000_000_000


class SyntheticNativeApi(Protocol):
    synthetic_environment_sha256: str
    synthetic_entry_sha256: str
    synthetic_runtime_fingerprint: str
    pending_io_resolved: bool
    loopback_endpoint: SyntheticLoopbackEndpoint

    def create_job(self, *, deadline_monotonic_ns: int) -> object | None: ...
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
    def worker_process_id(self, worker: object) -> int: ...
    def assign_process_to_job(
        self, job: object, worker: object, *, deadline_monotonic_ns: int
    ) -> bool: ...
    def deliver_request(
        self, worker: object, payload: bytes, *, deadline_monotonic_ns: int
    ) -> bool: ...
    def resume_thread(self, worker: object, *, deadline_monotonic_ns: int) -> int: ...
    def verify_active_synthetic_listener(
        self, worker: object, *, deadline_monotonic_ns: int
    ) -> NativeTcpRow | None: ...
    def connect_synthetic_listener(
        self, worker: object, *, deadline_monotonic_ns: int
    ) -> bool: ...
    def read_worker_reply(
        self, worker: object, *, deadline_monotonic_ns: int
    ) -> SyntheticNativeWorkerReply | None: ...
    def wait_for_process_exit(
        self, worker: object, *, deadline_monotonic_ns: int
    ) -> int | None: ...
    def verify_loopback_cleanup(
        self, worker: object, *, deadline_monotonic_ns: int
    ) -> PM2AMetadataLoopbackCleanupStatus: ...
    def terminate_process(
        self, worker: object, *, deadline_monotonic_ns: int
    ) -> None: ...
    def terminate_job(self, job: object, *, deadline_monotonic_ns: int) -> None: ...
    def close_worker(self, worker: object) -> bool: ...
    def close_job(self, job: object) -> bool: ...


def supervise_synthetic_native_qualification(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    source_certification_run_id: int,
    runtime: WindowsPythonRuntimeIdentity,
    native_api_factory: Callable[
        [object, WindowsPythonRuntimeIdentity], SyntheticNativeApi
    ],
    monotonic_ns: Callable[[], int] = time.monotonic_ns,
) -> PMOperationalNativeSyntheticPreparation | PMOperationalNativeSyntheticResult:
    """Reserve before effects; accept only a fully witnessed timely return.

    The synchronous OS boundary may overrun. An overrun consumes the attempt and
    can never become clean acceptance or trigger automatic retry.
    """
    prep_started = monotonic_ns()
    if (
        type(prep_started) is not int
        or prep_started < 0
        or type(runtime) is not WindowsPythonRuntimeIdentity
    ):
        raise ValueError("synthetic native clock or runtime rejected")
    prep_deadline = prep_started + PREPARATION_TOTAL_NS
    cold = prepare_pm_operational_native_synthetic_cold_source(
        attempt_id=attempt_id,
        expected_source_head=expected_source_head,
        expected_source_tree=expected_source_tree,
        source_certification_run_id=source_certification_run_id,
        preparation_deadline_monotonic_ns=prep_deadline,
        monotonic_ns=monotonic_ns,
    )
    if cold.session is None:
        return PMOperationalNativeSyntheticPreparation(
            cold.status,
            cold.reason,
            None,
        )
    started = monotonic_ns()
    if type(started) is not int or started < 0:
        raise ValueError("synthetic native clock or runtime rejected")
    stage_timings_ms: dict[str, float] = {
        "cold_preparation_ms": _elapsed_ms(prep_started, started)
    }

    def _safe_now() -> int | None:
        try:
            now = monotonic_ns()
            return now if type(now) is int and now >= 0 else None
        except Exception:
            return None

    def _record_stage(name: str, t_start: int | None) -> int | None:
        t_end = _safe_now()
        if t_start is not None and t_end is not None:
            stage_timings_ms[name] = _elapsed_ms(t_start, t_end)
        return t_end

    deadline = started + TOTAL_NS
    prepared = prepare_pm_operational_native_synthetic_attempt(
        attempt_id=attempt_id,
        expected_source_head=expected_source_head,
        expected_source_tree=expected_source_tree,
        source_certification_run_id=source_certification_run_id,
        deadline_monotonic_ns=deadline,
        monotonic_ns=monotonic_ns,
        authority_session=cold.session,
    )
    after_reservation = _record_stage("reservation_ms", started)
    if prepared.reservation is None:
        return prepared
    reservation = prepared.reservation
    api: SyntheticNativeApi | None = None
    job: object | None = None
    worker: object | None = None
    listener: NativeTcpRow | None = None
    reply: SyntheticNativeWorkerReply | None = None
    exit_code: int | None = None
    early_exit_code: int | None = None
    worker_failure_reason: str | None = None
    process_exit_origin = "EXIT_NOT_OBSERVED"
    failure_diagnostics: dict[str, object] | None = None
    current_stage = "PRE_JOB_VALIDATION"
    loopback_closed = False
    worker_closed = False
    job_closed = False
    job_configured = False
    suspended = False
    assignment_attempted = False
    assigned = False
    delivered = False
    resume_attempts = 0
    resume_previous_count: int | None = None
    connected = False
    exit_observed_before_deadline = False
    reason = "QUALIFICATION_BLOCKED"
    ambiguous = False
    operator_interrupt_observed = False
    worker_pid: int | None = None

    def within() -> bool:
        try:
            now = monotonic_ns()
            return type(now) is int and 0 <= now < deadline
        except Exception:
            return False

    try:
        current_stage = "PRE_JOB_VALIDATION"
        t_stage = after_reservation if after_reservation is not None else _safe_now()
        try:
            source_ok_before_create = within() and (
                pm_operational_native_synthetic_source_is_current(reservation)
            )
        finally:
            t_stage = _record_stage("pre_job_validation_ms", t_stage)
        if not source_ok_before_create:
            reason = "SOURCE_CHANGED_BEFORE_CREATE"
        else:
            api = native_api_factory(reservation, runtime)
            if type(api.loopback_endpoint) is not SyntheticLoopbackEndpoint:
                reason = "SYNTHETIC_ENDPOINT_REJECTED"
            else:
                current_stage = "JOB_SETUP"
                t_job = _safe_now()
                try:
                    job = api.create_job(deadline_monotonic_ns=deadline)
                    if job is not None:
                        job_configured = (
                            api.set_job_limits(
                                job,
                                active_process_limit=1,
                                kill_on_job_close=True,
                                deadline_monotonic_ns=deadline,
                            )
                            is True
                        )
                finally:
                    _record_stage("job_setup_ms", t_job)
                if job is None:
                    reason = "JOB_CREATE_FAILED"
                elif not job_configured or not within():
                    reason = "JOB_CONFIGURATION_FAILED"
                else:
                    current_stage = "PROCESS_CREATION"
                    t_create = _safe_now()
                    try:
                        worker = api.create_suspended_worker(
                            deadline_monotonic_ns=deadline
                        )
                    finally:
                        _record_stage("process_creation_ms", t_create)
                    suspended = worker is not None
                    if not suspended:
                        reason = "WORKER_CREATE_FAILED"
                    else:
                        worker_pid = api.worker_process_id(worker)
                        assignment_attempted = True
                        current_stage = "JOB_ASSIGNMENT"
                        t_assign = _safe_now()
                        try:
                            assigned = (
                                api.assign_process_to_job(
                                    job, worker, deadline_monotonic_ns=deadline
                                )
                                is True
                            )
                        finally:
                            _record_stage("job_assignment_ms", t_assign)
                        if not assigned or not within():
                            reason = "JOB_ASSIGNMENT_FAILED"
                        else:
                            current_stage = "WORKER_CLAIM"
                            t_claim = _safe_now()
                            try:
                                claim = create_pm_operational_native_synthetic_worker_claim(
                                    reservation,
                                    runtime_fingerprint=api.synthetic_runtime_fingerprint,
                                    environment_sha256=api.synthetic_environment_sha256,
                                    entry_sha256=api.synthetic_entry_sha256,
                                    executable_sha256=runtime.executable_sha256,
                                    deadline_monotonic_ns=deadline,
                                )
                            finally:
                                _record_stage("worker_claim_ms", t_claim)
                            if claim is None:
                                reason = "WORKER_CLAIM_FAILED"
                            else:
                                request = SyntheticNativeWorkerRequest(
                                    attempt_id=attempt_id,
                                    expected_source_head=expected_source_head,
                                    expected_source_tree=expected_source_tree,
                                    source_certification_run_id=source_certification_run_id,
                                    attempt_record_sha256=reservation.attempt_record_sha256,
                                    worker_claim_sha256=claim[1],
                                    runtime_fingerprint=api.synthetic_runtime_fingerprint,
                                    environment_sha256=api.synthetic_environment_sha256,
                                    entry_sha256=api.synthetic_entry_sha256,
                                    executable_sha256=runtime.executable_sha256,
                                    deadline_monotonic_ns=deadline,
                                )
                                current_stage = "REQUEST_DELIVERY"
                                t_deliver = _safe_now()
                                try:
                                    delivered = (
                                        api.deliver_request(
                                            worker,
                                            encode_synthetic_native_request(request),
                                            deadline_monotonic_ns=deadline,
                                        )
                                        is True
                                    )
                                finally:
                                    _record_stage("request_delivery_ms", t_deliver)
                                if not delivered:
                                    reason = "REQUEST_DELIVERY_FAILED"
                                else:
                                    current_stage = "PRE_RELEASE_VALIDATION"
                                    t_pre_release = _safe_now()
                                    try:
                                        source_ok_before_release = within() and (
                                            pm_operational_native_synthetic_source_is_current(
                                                reservation
                                            )
                                        )
                                    finally:
                                        _record_stage(
                                            "pre_release_validation_ms", t_pre_release
                                        )
                                    if not source_ok_before_release:
                                        reason = "SOURCE_CHANGED_BEFORE_RELEASE"
                                    else:
                                        current_stage = "WORKER_RELEASE"
                                        t_release = _safe_now()
                                        try:
                                            resume_attempts = 1
                                            resume_previous_count = api.resume_thread(
                                                worker, deadline_monotonic_ns=deadline
                                            )
                                        finally:
                                            _record_stage(
                                                "worker_release_ms", t_release
                                            )
                                        if resume_previous_count != 1:
                                            reason = "RESUME_OUTCOME_UNKNOWN"
                                            ambiguous = True
                                        else:
                                            # The worker cannot reply until the parent sends the
                                            # fixed handshake. Poll only the process-owned TCP row,
                                            # and stop immediately if the worker has positively exited.
                                            current_stage = "LISTENER_VERIFICATION"
                                            t_listener = _safe_now()
                                            poll_exit = getattr(
                                                api, "poll_process_exit", None
                                            )
                                            try:
                                                while within():
                                                    listener = api.verify_active_synthetic_listener(
                                                        worker,
                                                        deadline_monotonic_ns=deadline,
                                                    )
                                                    if listener is not None:
                                                        break
                                                    if callable(poll_exit):
                                                        observed_exit = poll_exit(
                                                            worker
                                                        )
                                                        if type(observed_exit) is int:
                                                            early_exit_code = (
                                                                observed_exit
                                                            )
                                                            break
                                                    time.sleep(0.01)
                                            finally:
                                                _record_stage(
                                                    "listener_verification_ms",
                                                    t_listener,
                                                )
                                            if listener is None:
                                                if early_exit_code is not None:
                                                    exit_code = early_exit_code
                                                    process_exit_origin = (
                                                        "NATURAL_WORKER_EXIT"
                                                    )
                                                    worker_failure_reason = classify_synthetic_worker_exit_code(
                                                        early_exit_code
                                                    )
                                                    reason = (
                                                        worker_failure_reason
                                                        or "WORKER_EXITED_BEFORE_LISTENER"
                                                    )
                                                else:
                                                    reason = (
                                                        "ACTIVE_LISTENER_UNVERIFIED"
                                                    )
                                                ambiguous = True
                                            else:
                                                current_stage = "HANDSHAKE"
                                                t_handshake = _safe_now()
                                                try:
                                                    connected = (
                                                        api.connect_synthetic_listener(
                                                            worker,
                                                            deadline_monotonic_ns=deadline,
                                                        )
                                                        is True
                                                    )
                                                finally:
                                                    _record_stage(
                                                        "handshake_ms", t_handshake
                                                    )
                                                if not connected:
                                                    reason = "LOOPBACK_HANDSHAKE_FAILED"
                                                    ambiguous = True
                                                else:
                                                    current_stage = "REPLY_READ"
                                                    t_reply = _safe_now()
                                                    try:
                                                        reply = api.read_worker_reply(
                                                            worker,
                                                            deadline_monotonic_ns=deadline,
                                                        )
                                                    finally:
                                                        _record_stage(
                                                            "reply_ms", t_reply
                                                        )
                                                    if not _reply_matches(
                                                        reply, request, worker_pid
                                                    ):
                                                        reason = "WORKER_REPLY_INVALID"
                                                        failure_diagnostics = {
                                                            "stage": "REPLY_IDENTITY_MISMATCH",
                                                            "operation": "validate_reply_identity",
                                                            "win32_error": None,
                                                            "wait_result": None,
                                                        }
                                                        ambiguous = True
                                                    else:
                                                        reason = "SYNTHETIC_NATIVE_CONTAINMENT_QUALIFIED"
    except KeyboardInterrupt:
        operator_interrupt_observed = True
        ambiguous = True
        reason = "OPERATOR_INTERRUPT_DURING_NATIVE_ATTEMPT"
    except SyntheticNativeProtocolError:
        ambiguous = True
        if current_stage == "REPLY_READ":
            reason = "REPLY_DECODE_FAILED"
            failure_diagnostics = {
                "stage": "REPLY_DECODE_FAILED",
                "operation": "decode_reply",
                "win32_error": None,
                "wait_result": None,
            }
        else:
            reason = "NATIVE_OUTCOME_UNKNOWN"
            failure_diagnostics = {
                "stage": current_stage,
                "operation": "protocol_error",
                "win32_error": None,
                "wait_result": None,
            }
    except WindowsMetadataNativeError as exc:
        ambiguous = True
        stage = exc.failure_stage
        if stage in NATIVE_FAILURE_STAGES:
            reason = stage
            failure_diagnostics = {
                "stage": stage,
                "operation": _sanitize_operation(exc.failure_operation),
                "win32_error": exc.win32_error
                if type(exc.win32_error) is int and exc.win32_error >= 0
                else None,
                "wait_result": exc.wait_result
                if type(exc.wait_result) is int and exc.wait_result >= 0
                else None,
            }
        else:
            reason = "NATIVE_OUTCOME_UNKNOWN"
            failure_diagnostics = {
                "stage": current_stage,
                "operation": _sanitize_operation(exc.failure_operation),
                "win32_error": exc.win32_error
                if type(exc.win32_error) is int and exc.win32_error >= 0
                else None,
                "wait_result": exc.wait_result
                if type(exc.wait_result) is int and exc.wait_result >= 0
                else None,
            }
    except Exception:
        ambiguous = True
        reason = "NATIVE_OUTCOME_UNKNOWN"
        failure_diagnostics = {
            "stage": current_stage,
            "operation": "unexpected_exception",
            "win32_error": None,
            "wait_result": None,
        }

    t_cleanup = _safe_now()
    cleanup_termination_requested = False
    if api is not None and worker is not None:
        if reply is None:
            natural_exit: int | None = early_exit_code
            if natural_exit is None:
                poll_exit = getattr(api, "poll_process_exit", None)
                if callable(poll_exit):
                    try:
                        observed = poll_exit(worker)
                        if type(observed) is int:
                            natural_exit = observed
                            early_exit_code = observed
                            process_exit_origin = "NATURAL_WORKER_EXIT"
                    except KeyboardInterrupt:
                        operator_interrupt_observed = True
                        ambiguous = True
                    except Exception:
                        pass
            if natural_exit is None:
                cleanup_termination_requested = True
                try:
                    if not _terminate_worker_independently(
                        api,
                        worker=worker,
                        job=job,
                        assigned=assigned,
                        assignment_attempted=assignment_attempted,
                        deadline=deadline,
                    ):
                        ambiguous = True
                except KeyboardInterrupt:
                    operator_interrupt_observed = True
                    ambiguous = True
        t_exit = _safe_now()
        try:
            waited_exit = api.wait_for_process_exit(
                worker, deadline_monotonic_ns=deadline
            )
            exit_code = waited_exit if waited_exit is not None else early_exit_code
        except KeyboardInterrupt:
            exit_code = early_exit_code
            operator_interrupt_observed = True
            ambiguous = True
        except Exception:
            exit_code = early_exit_code
            ambiguous = True
        if exit_code is None and reply is not None and not operator_interrupt_observed:
            cleanup_termination_requested = True
            try:
                if not _terminate_worker_independently(
                    api,
                    worker=worker,
                    job=job,
                    assigned=assigned,
                    assignment_attempted=assignment_attempted,
                    deadline=deadline,
                ):
                    ambiguous = True
            except KeyboardInterrupt:
                operator_interrupt_observed = True
                ambiguous = True
            try:
                exit_code = api.wait_for_process_exit(
                    worker, deadline_monotonic_ns=deadline
                )
            except KeyboardInterrupt:
                exit_code = None
                operator_interrupt_observed = True
                ambiguous = True
            except Exception:
                exit_code = None
                ambiguous = True
        _record_stage("process_exit_ms", t_exit)
        if exit_code is not None:
            if cleanup_termination_requested:
                process_exit_origin = "PARENT_CLEANUP_TERMINATION"
            else:
                process_exit_origin = "NATURAL_WORKER_EXIT"
        if (
            worker_failure_reason is None
            and exit_code is not None
            and exit_code != 0
            and process_exit_origin == "NATURAL_WORKER_EXIT"
        ):
            worker_failure_reason = classify_synthetic_worker_exit_code(exit_code)
        exit_observed_before_deadline = exit_code is not None and within()
        if exit_code is not None and not exit_observed_before_deadline:
            ambiguous = True
        if exit_code is not None and resume_attempts and within():
            try:
                loopback_closed = (
                    api.verify_loopback_cleanup(worker, deadline_monotonic_ns=deadline)
                    is PM2AMetadataLoopbackCleanupStatus.VERIFIED_CLOSED
                )
            except KeyboardInterrupt:
                operator_interrupt_observed = True
                ambiguous = True
            except Exception:
                ambiguous = True
        try:
            worker_closed = api.close_worker(worker) is True
        except KeyboardInterrupt:
            operator_interrupt_observed = True
            ambiguous = True
        except Exception:
            ambiguous = True
    if api is not None and job is not None:
        try:
            job_closed = api.close_job(job) is True
        except KeyboardInterrupt:
            operator_interrupt_observed = True
            ambiguous = True
        except Exception:
            ambiguous = True
    _record_stage("cleanup_ms", t_cleanup)
    _record_stage("acceptance_total_before_persist_ms", started)
    pending_io_resolved = _safe_api_property(api, "pending_io_resolved", False)
    if (
        (worker is not None and (exit_code is None or not worker_closed))
        or (job is not None and not job_closed)
        or (api is not None and pending_io_resolved is not True)
    ):
        ambiguous = True
    if operator_interrupt_observed and not reason.startswith("OPERATOR_INTERRUPT"):
        reason = f"INTERRUPTED_{reason}"[:64]
    clean = (
        reason == "SYNTHETIC_NATIVE_CONTAINMENT_QUALIFIED"
        and not ambiguous
        and within()
        and exit_code == 0
        and loopback_closed
        and worker_closed
        and job_closed
        and api is not None
        and pending_io_resolved is True
        and listener is not None
        and listener.process_id == worker_pid
        and listener.state == 2
        and listener.local_address == "127.0.0.1"
        and listener.local_port == 18765
    )
    if not clean and reason == "SYNTHETIC_NATIVE_CONTAINMENT_QUALIFIED":
        reason = "CLEANUP_OR_DEADLINE_UNVERIFIED"
        ambiguous = True
    status = (
        "CLEAN" if clean else "AMBIGUOUS" if ambiguous or resume_attempts else "BLOCKED"
    )
    evidence = {
        "schema": "arch152-pm-operational-native-synthetic-evidence/v1",
        "qualification": "SYNTHETIC_NATIVE_CONTAINMENT_ONLY",
        "attempt_id": attempt_id,
        "expected_source_head": expected_source_head,
        "expected_source_tree": expected_source_tree,
        "source_certification_run_id": source_certification_run_id,
        "attempt_record_sha256": reservation.attempt_record_sha256,
        "status": status,
        "reason": reason,
        "runtime": {
            "direct_executable": runtime.direct_executable,
            "launcher_executable": runtime.launcher_executable,
            "executable_sha256": runtime.executable_sha256,
            "python_version": runtime.python_version,
            "source_root": runtime.source_root,
            "trusted_import_roots": list(runtime.trusted_import_roots),
            "runtime_fingerprint": _safe_api_property(
                api, "synthetic_runtime_fingerprint", ""
            ),
            "environment_sha256": _safe_api_property(
                api, "synthetic_environment_sha256", ""
            ),
            "entry_sha256": _safe_api_property(api, "synthetic_entry_sha256", ""),
        },
        "containment": {
            "job_configured": job_configured,
            "process_created_suspended": suspended,
            "assigned_before_resume": assigned,
            "request_delivered_before_resume": delivered,
            "inherited_handle_count": 2 if suspended else 0,
            "resume_attempts": resume_attempts,
            "resume_previous_count": resume_previous_count,
            "worker_claim_verified": reply is not None,
            "listener_active_witnessed": listener is not None,
            "listener_pid_matches_worker": listener is not None
            and listener.process_id == worker_pid,
            "listener_pid": listener.process_id if listener else 0,
            "listener_address": listener.local_address if listener else "",
            "listener_port": listener.local_port if listener else 0,
            "listener_state": listener.state if listener else 0,
            "loopback_peer_verified": reply is not None
            and reply.accepted_loopback_peer,
            "reply_binding_valid": reply is not None,
            "process_exit_witnessed": exit_code is not None,
            "process_exit_code": exit_code,
            "process_exit_before_deadline": exit_observed_before_deadline,
            "loopback_closed_after_exit": loopback_closed,
            "worker_handles_closed": worker_closed,
            "job_handle_closed": job_closed,
            "pending_io_resolved": pending_io_resolved,
        },
        "effects": dict.fromkeys(
            (
                "oauth_attempts",
                "credential_reads",
                "credential_writes",
                "browser_launches",
                "provider_requests",
                "external_network_attempts",
                "broker_orders",
                "order_reviews",
                "cancellations",
            ),
            0,
        ),
        "completed_before_deadline": clean and within(),
        "total_deadline_seconds": 60,
        "observed_at_utc": datetime.now(UTC).isoformat(),
        "worker_failure_reason": worker_failure_reason,
        "process_exit_origin": process_exit_origin,
        "failure_diagnostics": failure_diagnostics,
        "stage_timings_ms": stage_timings_ms,
    }
    return persist_pm_operational_native_synthetic_outcome(
        reservation,
        evidence,
        deadline_monotonic_ns=deadline,
        monotonic_ns=monotonic_ns,
    )


def _reply_matches(
    reply: SyntheticNativeWorkerReply | None,
    request: SyntheticNativeWorkerRequest,
    worker_pid: int | None,
) -> bool:
    return (
        type(reply) is SyntheticNativeWorkerReply
        and reply.process_id == worker_pid
        and reply.accepted_loopback_peer is True
        and reply.attempt_id == request.attempt_id
        and reply.expected_source_head == request.expected_source_head
        and reply.expected_source_tree == request.expected_source_tree
        and reply.source_certification_run_id == request.source_certification_run_id
        and reply.attempt_record_sha256 == request.attempt_record_sha256
        and reply.worker_claim_sha256 == request.worker_claim_sha256
        and reply.runtime_fingerprint == request.runtime_fingerprint
        and reply.environment_sha256 == request.environment_sha256
    )


def _terminate_worker_independently(
    api: SyntheticNativeApi,
    *,
    worker: object,
    job: object | None,
    assigned: bool,
    assignment_attempted: bool,
    deadline: int,
) -> bool:
    """Run each applicable containment termination under its own exception boundary."""
    all_ok = True
    interrupted = False
    if assigned and job is not None:
        try:
            api.terminate_job(job, deadline_monotonic_ns=deadline)
        except KeyboardInterrupt:
            all_ok = False
            interrupted = True
        except Exception:
            all_ok = False
        if interrupted:
            raise KeyboardInterrupt
        return all_ok
    try:
        api.terminate_process(worker, deadline_monotonic_ns=deadline)
    except KeyboardInterrupt:
        all_ok = False
        interrupted = True
    except Exception:
        all_ok = False
    if assignment_attempted and job is not None:
        try:
            api.terminate_job(job, deadline_monotonic_ns=deadline)
        except KeyboardInterrupt:
            all_ok = False
            interrupted = True
        except Exception:
            all_ok = False
    if interrupted:
        raise KeyboardInterrupt
    return all_ok


def _sanitize_operation(value: str | None) -> str:
    if (
        type(value) is str
        and value
        and len(value) <= 64
        and all(ch.isalnum() or ch in {"_", "-"} for ch in value)
    ):
        return value
    return "unknown"


def _elapsed_ms(start_ns: int, end_ns: int) -> float:
    return round(max(0, end_ns - start_ns) / 1_000_000, 3)


def _safe_api_property(
    api: SyntheticNativeApi | None, name: str, default: object
) -> object:
    if api is None:
        return default
    try:
        return getattr(api, name)
    except (Exception, KeyboardInterrupt):
        return default
