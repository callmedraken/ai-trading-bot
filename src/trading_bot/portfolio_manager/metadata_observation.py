"""One-shot, metadata-only PM2A schema observation.

Importing this module is inert. The only provider capability in the operation
is a private ``tools/list`` adapter; it never exposes the MCP client or a read
or mutation dispatcher. Captured schemas remain review evidence, not account,
order, or live-trading authority.
"""

from __future__ import annotations

import asyncio
import inspect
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
    write_pm2a_metadata_evidence,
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

    __slots__ = ("_list_method", "_trace", "_total_scope", "_deadline")

    def __init__(
        self,
        list_method: Callable[..., object],
        trace: _ProviderTrace,
        total_scope: asyncio.Timeout,
        deadline: float,
    ) -> None:
        self._list_method = list_method
        self._trace = trace
        self._total_scope = total_scope
        self._deadline = deadline

    async def list_tools(self, *, cursor: str | None) -> object:
        if self._trace.counters.tools_list_call_attempts >= MAX_METADATA_LIST_PAGES:
            self._trace.list_page_limit_reached = True
            raise _ListPageStopped from None
        if cursor is not None and (
            type(cursor) is not str or not cursor or len(cursor) > _MAX_CURSOR_LENGTH
        ):
            self._trace.list_operation_failed = True
            raise _ListPageStopped from None

        self._trace.counters.tools_list_call_attempts += 1
        loop = asyncio.get_running_loop()
        remaining = self._deadline - loop.time()
        if remaining <= 0:
            self._trace.total_deadline_exceeded = True
            raise _ListPageStopped from None
        request_budget = min(METADATA_REQUEST_DEADLINE_SECONDS, remaining)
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
    source_stable = pm2a_metadata_source_is_current(reservation)
    provider_started = (
        outcome.session_context_attempts > 0
        or outcome.oauth_factory_invocation_attempts > 0
        or (outcome.containment is not None and outcome.containment.resume_attempts > 0)
    )
    if not source_stable and provider_started:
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
    except Exception:
        now_ns = None
    if (
        outcome.containment is not None
        and outcome.containment.resume_attempts > 0
        and (type(now_ns) is not int or now_ns >= deadline_monotonic_ns)
        and outcome.status != MetadataObservationStatus.AMBIGUOUS.value
    ):
        outcome = replace(
            outcome,
            status=MetadataObservationStatus.AMBIGUOUS.value,
            reason="SUPERVISOR_DEADLINE_EXCEEDED",
        )
    try:
        evidence_file, digest = write_pm2a_metadata_evidence(reservation, outcome)
    except Exception:
        return MetadataObservationResult(
            MetadataObservationStatus.EVIDENCE_WRITE_FAILURE,
            "EVIDENCE_WRITE_FAILURE",
            None,
            None,
        )
    return MetadataObservationResult(
        MetadataObservationStatus(outcome.status),
        outcome.reason,
        evidence_file,
        digest,
    )


async def _observe_metadata_session(
    oauth_factory: Callable[[], object] | None,
    async_oauth_factory: Callable[[], Awaitable[object]] | None,
    trace: _ProviderTrace,
) -> _SessionOutcome:
    total_scope = asyncio.timeout(METADATA_TOTAL_DEADLINE_SECONDS)
    deadline = asyncio.get_running_loop().time() + METADATA_TOTAL_DEADLINE_SECONDS

    async def resolve_oauth() -> object:
        loop = asyncio.get_running_loop()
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
        if task is not None and task.cancelling():
            trace.externally_cancelled = True
            raise asyncio.CancelledError
        return oauth

    try:
        async with total_scope:
            trace.counters.session_context_attempts += 1
            oauth = await resolve_oauth()
            async with open_robinhood_client(lambda: oauth) as client:
                trace.counters.session_contexts_opened += 1
                list_method = getattr(client, "list_tools", None)
                if not callable(list_method):
                    trace.list_operation_failed = True
                    raise _ListPageStopped from None
                list_only = _ToolsListOnly(list_method, trace, total_scope, deadline)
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
