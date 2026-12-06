"""One-shot, metadata-only PM2A schema observation.

Importing this module is inert. The only provider capability in the operation
is a private ``tools/list`` adapter; it never exposes the MCP client or a read
or mutation dispatcher. Captured schemas remain review evidence, not account,
order, or live-trading authority.
"""

from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Final

from trading_bot.portfolio_manager.qualification_attempt import (
    PM2AMetadataAttemptOutcome,
    PM2AMetadataAttemptPreparation,
    PM2AMetadataAttemptReservation,
    PM2AMetadataPreparationStatus,
    PM2AMetadataToolClassification,
    pm2a_metadata_source_is_current,
    prepare_pm2a_metadata_attempt,
    write_pm2a_metadata_completion_receipt,
    write_pm2a_metadata_evidence,
)
from trading_bot.portfolio_manager.windows_metadata_transport import (
    LoopbackEndpoint,
    MetadataCredentialRejected,
    MetadataWireGuard,
)
from trading_bot.portfolio_manager.windows_metadata_worker import (
    _MetadataWorkerSourceWitness,
    _valid_worker_source_witness,
)
from trading_bot.robinhood_mcp.current_live_transport import open_robinhood_client
from trading_bot.robinhood_mcp.current_read_schema_qualification import (
    CurrentReadSchemaQualification,
    SchemaQualificationStatus,
    qualify_current_read_schemas,
)

MAX_METADATA_LIST_PAGES: Final = 20
METADATA_TOTAL_DEADLINE_SECONDS: Final = 60.0
METADATA_REQUEST_DEADLINE_SECONDS: Final = 10.0
_MAX_CURSOR_LENGTH: Final = 4096


class MetadataObservationStatus(StrEnum):
    CAPTURED_FOR_REVIEW = "CAPTURED_FOR_REVIEW"
    SCHEMA_INCOMPLETE = "SCHEMA_INCOMPLETE"
    SCHEMA_MALFORMED = "SCHEMA_MALFORMED"
    AMBIGUOUS = "AMBIGUOUS"
    CONTAINMENT_BLOCKED = "CONTAINMENT_BLOCKED"
    SOURCE_AUTHORITY_BLOCKED = "SOURCE_AUTHORITY_BLOCKED"
    SOURCE_CHANGED_BEFORE_PROVIDER = "SOURCE_CHANGED_BEFORE_PROVIDER"
    SOURCE_CHANGED_DURING_ATTEMPT = "SOURCE_CHANGED_DURING_ATTEMPT"
    ATTEMPT_ALREADY_CONSUMED = "ATTEMPT_ALREADY_CONSUMED"
    RESERVATION_FAILED = "RESERVATION_FAILED"
    EVIDENCE_WRITE_FAILURE = "EVIDENCE_WRITE_FAILURE"
    ASYNC_CONTEXT_REJECTED = "ASYNC_CONTEXT_REJECTED"


@dataclass(frozen=True, slots=True)
class MetadataObservationResult:
    status: MetadataObservationStatus
    reason: str
    evidence_file: Path | None
    evidence_sha256: str | None
    completion_receipt_file: Path | None = None
    completion_receipt_sha256: str | None = None
    verified_acceptance: VerifiedContemporaneousAcceptance | None = None

    @property
    def resume_qualified(self) -> bool:
        return has_verified_contemporaneous_acceptance(self)


_ACCEPTANCE_ISSUER = object()


@dataclass(frozen=True, slots=True)
class VerifiedContemporaneousAcceptance:
    """In-memory parent observation of both write returns before the deadline."""

    attempt_id: str
    evidence_sha256: str
    completion_receipt_sha256: str
    deadline_monotonic_ns: int
    evidence_return_monotonic_ns: int
    receipt_return_monotonic_ns: int
    evidence_file: Path
    completion_receipt_file: Path
    _issuer: object


def has_verified_contemporaneous_acceptance(
    result: MetadataObservationResult,
) -> bool:
    if type(result) is not MetadataObservationResult:
        return False
    acceptance = result.verified_acceptance
    return (
        result.status is MetadataObservationStatus.CAPTURED_FOR_REVIEW
        and type(acceptance) is VerifiedContemporaneousAcceptance
        and acceptance._issuer is _ACCEPTANCE_ISSUER
        and result.evidence_sha256 == acceptance.evidence_sha256
        and result.completion_receipt_sha256 == acceptance.completion_receipt_sha256
        and result.evidence_file == acceptance.evidence_file
        and result.completion_receipt_file == acceptance.completion_receipt_file
        and result.evidence_file is not None
        and result.completion_receipt_file is not None
        and result.evidence_file.name == "evidence.json"
        and result.completion_receipt_file.name == "completion-receipt.json"
        and result.evidence_file.parent == result.completion_receipt_file.parent
        and result.evidence_file.parent.name
        == f"arch152-pm2a-metadata-attempt-{acceptance.attempt_id}"
        and acceptance.attempt_id
        and type(acceptance.evidence_return_monotonic_ns) is int
        and type(acceptance.receipt_return_monotonic_ns) is int
        and acceptance.evidence_return_monotonic_ns
        <= acceptance.receipt_return_monotonic_ns
        and acceptance.evidence_return_monotonic_ns < acceptance.deadline_monotonic_ns
        and acceptance.receipt_return_monotonic_ns < acceptance.deadline_monotonic_ns
    )


@dataclass(slots=True)
class _AttemptCounters:
    oauth_factory_invocation_attempts: int = 0
    session_context_attempts: int = 0
    session_contexts_opened: int = 0
    tools_list_call_attempts: int = 0
    tools_list_pages_received: int = 0


@dataclass(slots=True)
class _ProviderTrace:
    counters: _AttemptCounters
    schema_qualification: CurrentReadSchemaQualification | None = None
    request_deadline_exceeded: bool = False
    total_deadline_exceeded: bool = False
    list_page_limit_reached: bool = False
    list_operation_failed: bool = False
    externally_cancelled: bool = False


@dataclass(frozen=True, slots=True)
class _SessionOutcome:
    status: MetadataObservationStatus
    reason: str
    schema_qualification: CurrentReadSchemaQualification | None


class _ListPageStopped(Exception):
    """Fixed internal stop used after a bounded metadata page failure."""


class _SessionDeadlineExceeded(Exception):
    """Fixed stop after a synchronous opener callback returns past deadline."""


class _ToolsListOnly:
    """Expose one awaited, deadline-bound list method and nothing else."""

    __slots__ = (
        "_list_method",
        "_trace",
        "_total_scope",
        "_deadline",
        "_list_reserver",
    )

    def __init__(
        self,
        list_method: Callable[..., object],
        trace: _ProviderTrace,
        total_scope: asyncio.Timeout,
        deadline: float,
        list_reserver: Callable[[str | None], float] | None = None,
    ) -> None:
        self._list_method = list_method
        self._trace = trace
        self._total_scope = total_scope
        self._deadline = deadline
        self._list_reserver = list_reserver

    async def list_tools(self, *, cursor: str | None) -> object:
        if self._trace.counters.tools_list_call_attempts >= MAX_METADATA_LIST_PAGES:
            self._trace.list_page_limit_reached = True
            raise _ListPageStopped from None
        if cursor is not None and (
            type(cursor) is not str or not cursor or len(cursor) > _MAX_CURSOR_LENGTH
        ):
            self._trace.list_operation_failed = True
            raise _ListPageStopped from None

        loop = asyncio.get_running_loop()
        remaining = self._deadline - loop.time()
        if remaining <= 0:
            self._trace.total_deadline_exceeded = True
            raise _ListPageStopped from None
        wire_budget = (
            METADATA_REQUEST_DEADLINE_SECONDS
            if self._list_reserver is None
            else self._list_reserver(cursor)
        )
        self._trace.counters.tools_list_call_attempts += 1
        request_budget = min(METADATA_REQUEST_DEADLINE_SECONDS, remaining, wire_budget)
        request_scope = asyncio.timeout(request_budget)
        try:
            async with request_scope:
                page = self._list_method(cursor=cursor)
                if not isinstance(page, Awaitable):
                    self._trace.list_operation_failed = True
                    raise _ListPageStopped from None
                page = await page
        except asyncio.CancelledError:
            if self._total_scope.expired() or loop.time() >= self._deadline:
                self._trace.total_deadline_exceeded = True
            elif request_scope.expired():
                if remaining <= METADATA_REQUEST_DEADLINE_SECONDS:
                    self._trace.total_deadline_exceeded = True
                else:
                    self._trace.request_deadline_exceeded = True
            else:
                self._trace.externally_cancelled = True
            raise
        except TimeoutError:
            if (
                self._total_scope.expired()
                or remaining <= METADATA_REQUEST_DEADLINE_SECONDS
            ):
                self._trace.total_deadline_exceeded = True
            else:
                self._trace.request_deadline_exceeded = True
            raise _ListPageStopped from None
        except _ListPageStopped:
            raise
        except Exception:
            self._trace.list_operation_failed = True
            raise _ListPageStopped from None

        if request_scope.expired():
            if remaining <= METADATA_REQUEST_DEADLINE_SECONDS:
                self._trace.total_deadline_exceeded = True
            else:
                self._trace.request_deadline_exceeded = True
            raise _ListPageStopped from None
        if self._total_scope.expired() or loop.time() > self._deadline:
            self._trace.total_deadline_exceeded = True
            raise _ListPageStopped from None
        self._trace.counters.tools_list_pages_received += 1
        return page


def run_pm2a_metadata_observation(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    source_certification_run_id: int,
    oauth_factory: Callable[[], object],
) -> MetadataObservationResult:
    """Run the bounded metadata observation from a synchronous caller.

    The provider phase is implemented by
    :func:`run_pm2a_metadata_observation_async`. This wrapper deliberately
    rejects an active event loop so callers that need cancellation can await
    the async entry point directly. ``source_certification_run_id`` must name
    the exact hosted FULL source run for the reviewed current executable.
    """
    if not callable(oauth_factory):
        raise TypeError("oauth_factory must be callable")
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        return MetadataObservationResult(
            MetadataObservationStatus.ASYNC_CONTEXT_REJECTED,
            "ASYNC_CONTEXT_REJECTED",
            None,
            None,
        )

    return asyncio.run(
        run_pm2a_metadata_observation_async(
            attempt_id=attempt_id,
            expected_source_head=expected_source_head,
            expected_source_tree=expected_source_tree,
            source_certification_run_id=source_certification_run_id,
            oauth_factory=oauth_factory,
        )
    )


async def run_pm2a_metadata_observation_async(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    source_certification_run_id: int,
    oauth_factory: Callable[[], object] | None = None,
    async_oauth_factory: Callable[[], Awaitable[object]] | None = None,
) -> MetadataObservationResult:
    """Await one cancellable, metadata-only PM2A observation.

    Exactly one of ``oauth_factory`` and ``async_oauth_factory`` must be
    provided. The latter is a small cooperative seam for callers that can
    construct authentication asynchronously; its result is passed to the
    existing MCP opener through a trivial synchronous closure. Reservation and
    evidence custody remain synchronous and create-once. The provider phase
    uses the existing MCP async context lifecycle and exposes only
    ``tools/list``. Cancellation is terminal: the reserved attempt is
    consumed, an ambiguous evidence record is attempted, and no retry is
    performed. A synchronous OAuth factory cannot be forcibly preempted, and
    an awaitable factory can suppress cancellation; the deadline/cancellation
    guard only prevents a late result from opening a session. The required
    ``source_certification_run_id`` binds custody to one exact hosted FULL run.
    """
    if (oauth_factory is None) == (async_oauth_factory is None):
        raise TypeError("provide exactly one OAuth factory")
    if oauth_factory is not None and not callable(oauth_factory):
        raise TypeError("oauth_factory must be callable")
    if async_oauth_factory is not None and not callable(async_oauth_factory):
        raise TypeError("async_oauth_factory must be callable")

    prepared = prepare_pm2a_metadata_attempt(
        attempt_id=attempt_id,
        expected_source_head=expected_source_head,
        expected_source_tree=expected_source_tree,
        source_certification_run_id=source_certification_run_id,
    )
    if prepared.reservation is None:
        return _preparation_result(prepared)
    reservation = prepared.reservation
    counters = _AttemptCounters()
    trace = _ProviderTrace(counters)

    if not pm2a_metadata_source_is_current(reservation):
        status = MetadataObservationStatus.SOURCE_CHANGED_BEFORE_PROVIDER
        reason = "SOURCE_CHANGED_BEFORE_PROVIDER"
        session_outcome = _SessionOutcome(status, reason, None)
    else:
        try:
            session_outcome = await _observe_metadata_session(
                oauth_factory,
                async_oauth_factory,
                trace,
            )
        except asyncio.CancelledError:
            source_stable = pm2a_metadata_source_is_current(reservation)
            outcome = _make_evidence_outcome(
                trace,
                status=MetadataObservationStatus.AMBIGUOUS,
                reason="OBSERVATION_CANCELLED",
                source_stable=source_stable,
            )
            try:
                write_pm2a_metadata_evidence(reservation, outcome)
            except Exception:
                pass
            raise

    source_stable = pm2a_metadata_source_is_current(reservation)
    provider_started = (
        counters.session_context_attempts > 0
        or counters.oauth_factory_invocation_attempts > 0
    )
    if not source_stable and provider_started:
        session_outcome = _SessionOutcome(
            MetadataObservationStatus.SOURCE_CHANGED_DURING_ATTEMPT,
            "SOURCE_CHANGED_DURING_ATTEMPT",
            session_outcome.schema_qualification,
        )
    outcome = _make_evidence_outcome(
        trace,
        status=session_outcome.status,
        reason=session_outcome.reason,
        source_stable=source_stable,
        schema_qualification=session_outcome.schema_qualification,
    )
    try:
        evidence_file, digest = write_pm2a_metadata_evidence(reservation, outcome)
    except Exception:
        if (
            not provider_started
            and session_outcome.status
            is MetadataObservationStatus.SOURCE_CHANGED_BEFORE_PROVIDER
        ):
            return MetadataObservationResult(
                session_outcome.status,
                session_outcome.reason,
                None,
                None,
            )
        return MetadataObservationResult(
            MetadataObservationStatus.EVIDENCE_WRITE_FAILURE,
            "EVIDENCE_WRITE_FAILURE",
            None,
            None,
        )
    return MetadataObservationResult(
        session_outcome.status,
        session_outcome.reason,
        evidence_file,
        digest,
    )


def persist_pm2a_metadata_outcome(
    reservation: PM2AMetadataAttemptReservation,
    outcome: PM2AMetadataAttemptOutcome,
    *,
    deadline_monotonic_ns: int,
    monotonic_ns: Callable[[], int],
) -> MetadataObservationResult:
    """Recheck source identity and let the parent write one terminal result."""
    interrupted = False
    from trading_bot.portfolio_manager.qualification_attempt import (
        _bounded_native_git_io,
    )

    try:
        with _bounded_native_git_io(deadline_monotonic_ns, monotonic_ns):
            source_stable = pm2a_metadata_source_is_current(reservation)
    except KeyboardInterrupt:
        interrupted = True
        source_stable = False
    except Exception:
        source_stable = False
    provider_started = (
        outcome.session_context_attempts > 0
        or outcome.oauth_factory_invocation_attempts > 0
        or (outcome.containment is not None and outcome.containment.resume_attempts > 0)
    )
    if interrupted:
        outcome = replace(
            outcome,
            status=MetadataObservationStatus.AMBIGUOUS.value,
            reason="OBSERVATION_CANCELLED",
            source_stable=False,
        )
    elif not source_stable and provider_started:
        if outcome.status == MetadataObservationStatus.AMBIGUOUS.value:
            outcome = replace(outcome, source_stable=False)
        else:
            outcome = replace(
                outcome,
                status=MetadataObservationStatus.SOURCE_CHANGED_DURING_ATTEMPT.value,
                reason="SOURCE_CHANGED_DURING_ATTEMPT",
                source_stable=False,
            )
    else:
        outcome = replace(outcome, source_stable=source_stable)
    if (
        outcome.containment is None
        and outcome.status != MetadataObservationStatus.AMBIGUOUS.value
    ):
        outcome = replace(
            outcome,
            status=MetadataObservationStatus.AMBIGUOUS.value,
            reason="WORKER_RESULT_INVALID",
            provider_attempts_complete=False,
        )
    try:
        now_ns = monotonic_ns()
    except (Exception, KeyboardInterrupt):
        now_ns = None
    if (
        type(now_ns) is not int or now_ns >= deadline_monotonic_ns
    ) and outcome.status != MetadataObservationStatus.AMBIGUOUS.value:
        outcome = replace(
            outcome,
            status=MetadataObservationStatus.AMBIGUOUS.value,
            reason="SUPERVISOR_DEADLINE_EXCEEDED",
        )
    try:
        evidence_file, digest = write_pm2a_metadata_evidence(reservation, outcome)
    except KeyboardInterrupt:
        return MetadataObservationResult(
            MetadataObservationStatus.AMBIGUOUS,
            "OBSERVATION_CANCELLED",
            None,
            None,
        )
    except Exception:
        if _deadline_expired(monotonic_ns, deadline_monotonic_ns):
            return MetadataObservationResult(
                MetadataObservationStatus.AMBIGUOUS,
                "SUPERVISOR_DEADLINE_EXCEEDED",
                None,
                None,
            )
        return MetadataObservationResult(
            MetadataObservationStatus.EVIDENCE_WRITE_FAILURE,
            "EVIDENCE_WRITE_FAILURE",
            None,
            None,
        )
    evidence_return_ns = _clock_ns(monotonic_ns)
    if evidence_return_ns is None or evidence_return_ns >= deadline_monotonic_ns:
        return MetadataObservationResult(
            MetadataObservationStatus.AMBIGUOUS,
            "SUPERVISOR_DEADLINE_EXCEEDED",
            evidence_file,
            digest,
        )
    claim_sha256 = (
        outcome.containment.worker_claim_sha256
        if outcome.containment is not None
        else None
    )
    if _deadline_expired(monotonic_ns, deadline_monotonic_ns):
        return MetadataObservationResult(
            MetadataObservationStatus.AMBIGUOUS,
            "SUPERVISOR_DEADLINE_EXCEEDED",
            evidence_file,
            digest,
        )
    try:
        receipt_file, receipt_sha256 = write_pm2a_metadata_completion_receipt(
            reservation,
            evidence_sha256=digest,
            worker_claim_sha256=claim_sha256,
        )
    except KeyboardInterrupt:
        return MetadataObservationResult(
            MetadataObservationStatus.AMBIGUOUS,
            "OBSERVATION_CANCELLED",
            evidence_file,
            digest,
        )
    except Exception:
        if _deadline_expired(monotonic_ns, deadline_monotonic_ns):
            return MetadataObservationResult(
                MetadataObservationStatus.AMBIGUOUS,
                "SUPERVISOR_DEADLINE_EXCEEDED",
                evidence_file,
                digest,
            )
        return MetadataObservationResult(
            MetadataObservationStatus.EVIDENCE_WRITE_FAILURE,
            "EVIDENCE_WRITE_FAILURE",
            evidence_file,
            digest,
        )
    receipt_return_ns = _clock_ns(monotonic_ns)
    if receipt_return_ns is None or receipt_return_ns >= deadline_monotonic_ns:
        return MetadataObservationResult(
            MetadataObservationStatus.AMBIGUOUS,
            "SUPERVISOR_DEADLINE_EXCEEDED",
            evidence_file,
            digest,
            receipt_file,
            receipt_sha256,
        )
    result_status = MetadataObservationStatus(outcome.status)
    acceptance = None
    if result_status is MetadataObservationStatus.CAPTURED_FOR_REVIEW:
        acceptance = VerifiedContemporaneousAcceptance(
            reservation.attempt_id,
            digest,
            receipt_sha256,
            deadline_monotonic_ns,
            evidence_return_ns,
            receipt_return_ns,
            evidence_file,
            receipt_file,
            _ACCEPTANCE_ISSUER,
        )
    result = MetadataObservationResult(
        result_status,
        outcome.reason,
        evidence_file,
        digest,
        receipt_file,
        receipt_sha256,
        acceptance,
    )
    if _deadline_expired(monotonic_ns, deadline_monotonic_ns):
        return replace(
            result,
            status=MetadataObservationStatus.AMBIGUOUS,
            reason="SUPERVISOR_DEADLINE_EXCEEDED",
            verified_acceptance=None,
        )
    return result


def _clock_ns(monotonic_ns: Callable[[], int]) -> int | None:
    try:
        value = monotonic_ns()
    except Exception:
        return None
    return value if type(value) is int and value >= 0 else None


def _deadline_expired(
    monotonic_ns: Callable[[], int], deadline_monotonic_ns: int
) -> bool:
    now = _clock_ns(monotonic_ns)
    return now is None or now >= deadline_monotonic_ns


async def _observe_metadata_session(
    oauth_factory: Callable[[], object] | None,
    async_oauth_factory: Callable[[], Awaitable[object]] | None,
    trace: _ProviderTrace,
    *,
    total_timeout_seconds: float | None = None,
    session_opener: Callable[[object], object] | None = None,
    list_reserver: Callable[[str | None], float] | None = None,
    absolute_deadline_monotonic_ns: int | None = None,
    monotonic_ns: Callable[[], int] = time.monotonic_ns,
) -> _SessionOutcome:
    if total_timeout_seconds is None:
        total_timeout_seconds = METADATA_TOTAL_DEADLINE_SECONDS
    if (
        type(total_timeout_seconds) not in {int, float}
        or not 0 < total_timeout_seconds <= METADATA_TOTAL_DEADLINE_SECONDS
        or (
            absolute_deadline_monotonic_ns is not None
            and (
                type(absolute_deadline_monotonic_ns) is not int
                or absolute_deadline_monotonic_ns <= 0
            )
        )
        or not callable(monotonic_ns)
    ):
        raise ValueError("metadata total timeout rejected")
    total_scope = asyncio.timeout(total_timeout_seconds)
    deadline = asyncio.get_running_loop().time() + total_timeout_seconds

    def require_absolute_time() -> None:
        if absolute_deadline_monotonic_ns is not None and _deadline_expired(
            monotonic_ns, absolute_deadline_monotonic_ns
        ):
            trace.total_deadline_exceeded = True
            raise _SessionDeadlineExceeded

    async def resolve_oauth() -> object:
        loop = asyncio.get_running_loop()
        require_absolute_time()
        if total_scope.expired() or loop.time() >= deadline:
            trace.total_deadline_exceeded = True
            raise _SessionDeadlineExceeded
        task = asyncio.current_task()
        if task is not None and task.cancelling():
            trace.externally_cancelled = True
            raise asyncio.CancelledError
        trace.counters.oauth_factory_invocation_attempts += 1
        if async_oauth_factory is not None:
            candidate = async_oauth_factory()
            if not inspect.isawaitable(candidate):
                trace.list_operation_failed = True
                raise _ListPageStopped from None
            oauth = await candidate
        else:
            assert oauth_factory is not None
            oauth = oauth_factory()
        if total_scope.expired() or loop.time() >= deadline:
            trace.total_deadline_exceeded = True
            raise _SessionDeadlineExceeded
        require_absolute_time()
        if task is not None and task.cancelling():
            trace.externally_cancelled = True
            raise asyncio.CancelledError
        return oauth

    try:
        async with total_scope:
            trace.counters.session_context_attempts += 1
            oauth = await resolve_oauth()
            require_absolute_time()
            session_context = (
                open_robinhood_client(lambda: oauth)
                if session_opener is None
                else session_opener(oauth)
            )
            require_absolute_time()
            async with session_context as client:
                trace.counters.session_contexts_opened += 1
                list_method = getattr(client, "list_tools", None)
                if not callable(list_method):
                    trace.list_operation_failed = True
                    raise _ListPageStopped from None
                list_only = _ToolsListOnly(
                    list_method,
                    trace,
                    total_scope,
                    deadline,
                    list_reserver,
                )
                result = await qualify_current_read_schemas(list_only.list_tools)
                trace.schema_qualification = result
                if trace.externally_cancelled:
                    raise asyncio.CancelledError
                if total_scope.expired() or trace.total_deadline_exceeded:
                    return _SessionOutcome(
                        MetadataObservationStatus.AMBIGUOUS,
                        "TOTAL_DEADLINE_EXCEEDED",
                        result,
                    )
                if trace.request_deadline_exceeded:
                    return _SessionOutcome(
                        MetadataObservationStatus.AMBIGUOUS,
                        "TOOLS_LIST_REQUEST_DEADLINE_EXCEEDED",
                        result,
                    )
                if trace.list_operation_failed:
                    return _SessionOutcome(
                        MetadataObservationStatus.AMBIGUOUS,
                        "PROVIDER_SESSION_OR_LIST_FAILED",
                        result,
                    )
                if trace.list_page_limit_reached:
                    return _SessionOutcome(
                        MetadataObservationStatus.SCHEMA_INCOMPLETE,
                        "TOOLS_LIST_PAGE_LIMIT_REACHED",
                        result,
                    )
                return _schema_outcome(result)
    except asyncio.CancelledError:
        if total_scope.expired():
            trace.total_deadline_exceeded = True
            return _SessionOutcome(
                MetadataObservationStatus.AMBIGUOUS,
                "TOTAL_DEADLINE_EXCEEDED",
                trace.schema_qualification,
            )
        raise
    except TimeoutError:
        if total_scope.expired():
            trace.total_deadline_exceeded = True
            return _SessionOutcome(
                MetadataObservationStatus.AMBIGUOUS,
                "TOTAL_DEADLINE_EXCEEDED",
                trace.schema_qualification,
            )
        return _SessionOutcome(
            MetadataObservationStatus.AMBIGUOUS,
            "PROVIDER_SESSION_OR_LIST_FAILED",
            trace.schema_qualification,
        )
    except MetadataCredentialRejected:
        return _SessionOutcome(
            MetadataObservationStatus.AMBIGUOUS,
            "METADATA_CREDENTIAL_REJECTED",
            trace.schema_qualification,
        )
    except Exception:
        if total_scope.expired() or trace.total_deadline_exceeded:
            trace.total_deadline_exceeded = True
            return _SessionOutcome(
                MetadataObservationStatus.AMBIGUOUS,
                "TOTAL_DEADLINE_EXCEEDED",
                trace.schema_qualification,
            )
        return _SessionOutcome(
            MetadataObservationStatus.AMBIGUOUS,
            "PROVIDER_SESSION_OR_LIST_FAILED",
            trace.schema_qualification,
        )


def run_pm2a_metadata_worker_operation(
    reservation: PM2AMetadataAttemptReservation,
    deadline_monotonic_ns: int,
    *,
    loopback_redirect_uri: str | None,
    source_witness: _MetadataWorkerSourceWitness,
    oauth_factory: Callable[[], object],
    session_opener: Callable[[object, MetadataWireGuard], object],
    monotonic_ns: Callable[[], int] = time.monotonic_ns,
) -> PM2AMetadataAttemptOutcome:
    """Run one guarded phase through explicitly supplied auth/session seams.

    No production provider or credential composition is supplied here. Tests
    inject only fake auth and session objects; an owner must review any real
    composition separately.
    """
    if (
        type(reservation) is not PM2AMetadataAttemptReservation
        or type(deadline_monotonic_ns) is not int
        or deadline_monotonic_ns <= 0
        or not _valid_worker_source_witness(reservation, source_witness)
        or source_witness.deadline_monotonic_ns != deadline_monotonic_ns
        or source_witness.loopback_redirect_uri != loopback_redirect_uri
        or not callable(oauth_factory)
        or not callable(session_opener)
        or not callable(monotonic_ns)
    ):
        raise TypeError("metadata worker operation dependencies rejected")
    if loopback_redirect_uri is not None:
        LoopbackEndpoint.from_redirect_uri(loopback_redirect_uri)
    now = _clock_ns(monotonic_ns)
    if now is None or now >= deadline_monotonic_ns:
        return _make_evidence_outcome(
            _ProviderTrace(_AttemptCounters()),
            status=MetadataObservationStatus.AMBIGUOUS,
            reason="SUPERVISOR_DEADLINE_EXCEEDED",
            source_stable=False,
        )
    trace = _ProviderTrace(_AttemptCounters())
    guard = MetadataWireGuard(
        deadline_monotonic_ns=deadline_monotonic_ns,
        monotonic_ns=monotonic_ns,
    )

    remaining_seconds = min(
        METADATA_TOTAL_DEADLINE_SECONDS,
        max(0.0, (deadline_monotonic_ns - now) / 1_000_000_000),
    )
    try:
        session_outcome = asyncio.run(
            _observe_metadata_session(
                oauth_factory,
                None,
                trace,
                total_timeout_seconds=remaining_seconds,
                session_opener=lambda oauth: session_opener(oauth, guard),
                list_reserver=guard.bounded_list_call,
                absolute_deadline_monotonic_ns=deadline_monotonic_ns,
                monotonic_ns=monotonic_ns,
            )
        )
    except Exception:
        session_outcome = _SessionOutcome(
            MetadataObservationStatus.AMBIGUOUS,
            "PROVIDER_SESSION_OR_LIST_FAILED",
            trace.schema_qualification,
        )
    failure_reason = guard.failure_reason
    if failure_reason is not None:
        session_outcome = _SessionOutcome(
            MetadataObservationStatus.AMBIGUOUS,
            failure_reason,
            session_outcome.schema_qualification,
        )
    elif (
        session_outcome.reason == "PROVIDER_SESSION_OR_LIST_FAILED"
        and trace.list_operation_failed
        and trace.counters.session_contexts_opened
    ):
        session_outcome = replace(session_outcome, reason="METADATA_PAGINATION_FAILED")

    wire_counts_match = (
        trace.counters.tools_list_call_attempts == guard.tools_list_attempts
    )
    trace.counters.tools_list_call_attempts = guard.tools_list_attempts
    outcome = _make_evidence_outcome(
        trace,
        status=session_outcome.status,
        reason=session_outcome.reason,
        source_stable=source_witness.parent_source_verified,
        schema_qualification=session_outcome.schema_qualification,
    )
    final_now = _clock_ns(monotonic_ns)
    provider_complete = (
        session_outcome.status is not MetadataObservationStatus.AMBIGUOUS
        and not guard.failed
        and wire_counts_match
        and final_now is not None
        and final_now < deadline_monotonic_ns
    )
    return replace(outcome, provider_attempts_complete=provider_complete)


def _schema_outcome(
    result: CurrentReadSchemaQualification,
) -> _SessionOutcome:
    if result.status is SchemaQualificationStatus.MALFORMED:
        return _SessionOutcome(
            MetadataObservationStatus.SCHEMA_MALFORMED,
            "PROVIDER_SCHEMA_MALFORMED",
            result,
        )
    if result.status is SchemaQualificationStatus.INCOMPLETE:
        return _SessionOutcome(
            MetadataObservationStatus.SCHEMA_INCOMPLETE,
            "PROVIDER_SCHEMA_INCOMPLETE",
            result,
        )
    return _SessionOutcome(
        MetadataObservationStatus.CAPTURED_FOR_REVIEW,
        "SCHEMAS_CAPTURED_FOR_REVIEW_ONLY",
        result,
    )


def _make_evidence_outcome(
    trace: _ProviderTrace,
    *,
    status: MetadataObservationStatus,
    reason: str,
    source_stable: bool,
    schema_qualification: CurrentReadSchemaQualification | None = None,
) -> PM2AMetadataAttemptOutcome:
    schema = (
        trace.schema_qualification
        if schema_qualification is None
        else schema_qualification
    )
    return PM2AMetadataAttemptOutcome(
        status=status.value,
        reason=reason,
        source_stable=source_stable,
        oauth_factory_invocation_attempts=(
            trace.counters.oauth_factory_invocation_attempts
        ),
        session_context_attempts=trace.counters.session_context_attempts,
        session_contexts_opened=trace.counters.session_contexts_opened,
        tools_list_call_attempts=trace.counters.tools_list_call_attempts,
        tools_list_pages_received=trace.counters.tools_list_pages_received,
        total_deadline_seconds=METADATA_TOTAL_DEADLINE_SECONDS,
        per_request_deadline_seconds=min(
            METADATA_REQUEST_DEADLINE_SECONDS,
            METADATA_TOTAL_DEADLINE_SECONDS,
        ),
        schema_qualification=schema,
        tool_classifications=() if schema is None else _classify_tools(schema),
    )


def _classify_tools(
    result: CurrentReadSchemaQualification,
) -> tuple[PM2AMetadataToolClassification, ...]:
    paginated_tools = {"get_equity_positions", "get_equity_orders"}
    row_collections = {
        "get_equity_positions": "positions[]",
        "get_equity_orders": "orders[]",
    }
    classifications: list[PM2AMetadataToolClassification] = []
    for fact in result.read_tools:
        input_shape = (
            "UNKNOWN"
            if not fact.advertised or fact.input_schema_sha256 is None
            else "CLOSED"
            if fact.input_arguments_complete
            and all(argument.types is not None for argument in fact.arguments)
            else "INCOMPLETE"
        )
        output_shape = (
            "UNKNOWN"
            if not fact.advertised or fact.output_schema_sha256 is None
            else "CLOSED"
            if fact.result_schema_shape_complete
            else "INCOMPLETE"
        )
        if fact.name in {"get_accounts", "get_portfolio"}:
            account_echo = _presence(fact.result_account_binding_paths)
        elif fact.name in row_collections:
            paths = fact.result_account_binding_paths
            if paths is None:
                account_echo = "UNKNOWN"
            else:
                row_path = row_collections[fact.name]
                account_echo = (
                    "PRESENT" if any(row_path in path for path in paths) else "ABSENT"
                )
        else:
            account_echo = "NOT_REQUIRED"

        if fact.name in paginated_tools:
            cursor_argument = (
                "PRESENT"
                if "cursor" in fact.pagination_arguments
                else "ABSENT"
                if fact.input_arguments_complete
                else "UNKNOWN"
            )
            cursor_response = _presence(
                fact.result_pagination_paths,
                fields=frozenset({"next", "next_cursor", "nextCursor"}),
            )
        else:
            cursor_argument = "NOT_REQUIRED"
            cursor_response = "NOT_REQUIRED"

        classifications.append(
            PM2AMetadataToolClassification(
                tool_name=fact.name,
                input_schema_shape=input_shape,
                output_schema_shape=output_shape,
                account_argument_status=fact.account_argument_status.value,
                account_echo_status=account_echo,
                cursor_argument_status=cursor_argument,
                cursor_response_status=cursor_response,
            )
        )
    return tuple(classifications)


def _presence(
    paths: tuple[str, ...] | None,
    *,
    fields: frozenset[str] | None = None,
) -> str:
    if paths is None:
        return "UNKNOWN"
    if fields is None:
        return "PRESENT" if paths else "ABSENT"
    return (
        "PRESENT"
        if any(path.rsplit(".", 1)[-1] in fields for path in paths)
        else "ABSENT"
    )


def _preparation_result(
    prepared: PM2AMetadataAttemptPreparation,
) -> MetadataObservationResult:
    mapping = {
        PM2AMetadataPreparationStatus.SOURCE_AUTHORITY_BLOCKED: (
            MetadataObservationStatus.SOURCE_AUTHORITY_BLOCKED
        ),
        PM2AMetadataPreparationStatus.ATTEMPT_ALREADY_CONSUMED: (
            MetadataObservationStatus.ATTEMPT_ALREADY_CONSUMED
        ),
        PM2AMetadataPreparationStatus.RESERVATION_FAILED: (
            MetadataObservationStatus.RESERVATION_FAILED
        ),
        PM2AMetadataPreparationStatus.READY: (
            MetadataObservationStatus.RESERVATION_FAILED
        ),
    }
    return MetadataObservationResult(
        mapping[prepared.status], prepared.reason, None, None
    )
