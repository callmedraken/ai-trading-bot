"""One-shot, sanitized PM2A read qualification attempt.

Importing this module is inert. The explicit operation reserves an attempt ID
and records the exact authorized source before opening any provider session.
Each attempt ID is create-once; a reserved directory left by a crash is
consumed and cannot be retried. A separately reviewed attempt must use a new
ID. Provider access is limited to the existing read schema qualifier and the
five-method current read transport.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
import stat
import subprocess
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Final

from trading_bot.desktop_paper.robinhood_read import data
from trading_bot.portfolio_manager.account_scope_observation import (
    ACCOUNT_SCOPE_OBSERVATION_REASONS,
)
from trading_bot.portfolio_manager.models import (
    PortfolioObservation,
)
from trading_bot.portfolio_manager.observation import (
    PortfolioObservationError,
    account_candidates,
    observe_robinhood_portfolio,
)
from trading_bot.robinhood_mcp.current_read_schema_qualification import (
    CurrentReadSchemaQualification,
    OrderScopeQualification,
    ReadToolSchemaFact,
    SchemaFieldStatus,
    SchemaQualificationStatus,
    qualify_current_read_provider,
)
from trading_bot.robinhood_mcp.current_read_transport import (
    READ_TOOLS,
    RobinhoodCurrentReadTransport,
)

_NATIVE_GIT_IO_DEADLINE: ContextVar[tuple[int, Callable[[], int]] | None] = ContextVar(
    "pm_native_git_io_deadline", default=None
)


@contextmanager
def _bounded_native_git_io(deadline_monotonic_ns: int, monotonic_ns: Callable[[], int]):
    if (
        type(deadline_monotonic_ns) is not int
        or deadline_monotonic_ns <= 0
        or not callable(monotonic_ns)
    ):
        raise ValueError("native Git I/O deadline is invalid")
    token: Token = _NATIVE_GIT_IO_DEADLINE.set((deadline_monotonic_ns, monotonic_ns))
    try:
        yield
    finally:
        _NATIVE_GIT_IO_DEADLINE.reset(token)


_REPO_ROOT: Final = Path(__file__).resolve().parents[3]
_EXPECTED_WORKTREE: Final = Path(
    r"F:\AI\worktrees\ai-trading-bot-portfolio-manager-current"
)
_EXPECTED_BRANCH: Final = "feature/robinhood-portfolio-manager-current"
_ATTEMPT_ROOT: Final = Path(r"F:\AI\temp")
_STATIC_FIRST_CALL_ARGUMENTS: Final[dict[str, frozenset[str]]] = {
    "get_accounts": frozenset(),
    "get_portfolio": frozenset({"account_number"}),
    "get_equity_positions": frozenset({"account_number"}),
    "get_equity_quotes": frozenset({"symbols"}),
    "get_equity_orders": frozenset(
        {"account_number", "placed_agent", "created_at_gte"}
    ),
}
_EXPECTED_ORIGIN: Final = "https://github.com/callmedraken/ai-trading-bot.git"
_FEATURE_REF: Final = "refs/heads/feature/robinhood-portfolio-manager-current"
_DEVELOP_REF: Final = "refs/heads/develop"
_OBJECT_ID = re.compile(r"[0-9a-f]{40}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_FINGERPRINT = re.compile(r"[0-9a-f]{64}\Z")
_ATTEMPT_ID = re.compile(r"[0-9a-f]{32}\Z")
_SAFE_REASON = re.compile(r"[A-Z0-9_]{1,64}\Z")
_QUOTE_MAX_AGE = timedelta(minutes=5)
_MAX_METADATA_RESERVATION_BYTES: Final = 16_384
_MAX_METADATA_TOTAL_DEADLINE_SECONDS: Final = 60.0
_MAX_METADATA_REQUEST_DEADLINE_SECONDS: Final = 10.0
_ACCOUNT_SCOPE_SCHEMA_BASELINE_ATTEMPT_ID: Final = "41396c3bfff9422ab9a31de38172396e"
_ACCOUNT_SCOPE_SCHEMA_BASELINE_PACKET_EVIDENCE_SHA256: Final = (
    "f9736e5e1170c2388062a38c2a5d8c2919bc690e138f2015011578a317e74dc7"
)
_ACCOUNT_SCOPE_SCHEMA_FINGERPRINTS: Final = (
    (
        "get_accounts",
        (
            "cd1a463c46d6264134447db17a8c3c7abe5b9a2488c6d759fea66da1f96b133e",
            "34fe12ebeaef18d6be9a31a99a255d8c5d571fe9bbf722d0e5e1b7dfeedc29a3",
        ),
    ),
    (
        "get_portfolio",
        (
            "22ef1e9a1124f2e4902e8bd81017f2ed0ce42b0b2ae2f3e2949f8f8589a8c986",
            "58f1626c646854cf8b354c251e39fe999327103724d163108698d7910b16996b",
        ),
    ),
    (
        "get_equity_positions",
        (
            "989491d0711a0844cdb991423abb77828ef9db9477c773f9790a19990a624ce6",
            "010ffc0de429a2916fc78792b5cfa2f62d80cab73d6d04d46776c53335ef7bf0",
        ),
    ),
    (
        "get_equity_quotes",
        (
            "359dc06d9dcaec8c64bc66a55fcee797698a3ab547df6bf63d1eab659146fe2a",
            "2c9902585f5fd79da4958692eb15cd5b00260992bdb0a0a06c4150b77d3b10f7",
        ),
    ),
    (
        "get_equity_orders",
        (
            "a97620b8c7ec6114313473414ea1f3b028d583265619e0fab518a52416157393",
            "676ae79486001b30e08b70e657762d8d7d3409fd27b0c25db3180e970029d712",
        ),
    ),
)
_ACCOUNT_SCOPE_OUTCOME_REASONS: Final = {
    "CAPTURED_FOR_REVIEW": frozenset({"ACCOUNT_SCOPE_OBSERVATION_COMPLETE"}),
    "SCHEMA_INCOMPLETE": frozenset({"PROVIDER_SCHEMA_INCOMPLETE"}),
    "SCHEMA_MALFORMED": frozenset({"PROVIDER_SCHEMA_MALFORMED"}),
    "SCHEMA_MISMATCH": frozenset(
        {
            "APPROVED_SCHEMA_FINGERPRINT_MISMATCH",
            "ACCOUNT_SCOPE_SCHEMA_INCOMPATIBLE",
        }
    ),
    "AMBIGUOUS": frozenset(
        set(ACCOUNT_SCOPE_OBSERVATION_REASONS)
        | {
            "OBSERVATION_CANCELLED",
            "ACCOUNT_SCOPE_WIRE_POLICY_REJECTED",
            "ACCOUNT_SCOPE_CREDENTIAL_REJECTED",
            "ACCOUNT_SCOPE_HTTP_AUTHORIZATION_REJECTED",
            "ACCOUNT_SCOPE_HTTP_RESPONSE_REJECTED",
            "ACCOUNT_SCOPE_RESPONSE_CORRELATION_REJECTED",
            "ACCOUNT_SCOPE_RESPONSE_TOO_LARGE",
            "ACCOUNT_SCOPE_SESSION_FAILED",
            "ACCOUNT_SCOPE_CANCELLED",
            "ACCOUNT_SCOPE_DEADLINE_EXCEEDED",
            "SUPERVISOR_DEADLINE_EXCEEDED",
            "JOB_CONFIGURATION_OUTCOME_UNKNOWN",
            "JOB_ASSIGNMENT_OUTCOME_UNKNOWN",
            "REQUEST_DELIVERY_OUTCOME_UNKNOWN",
            "WORKER_CREATION_OUTCOME_UNKNOWN",
            "WORKER_RESUME_OUTCOME_UNKNOWN",
            "WORKER_EXIT_NONZERO",
            "WORKER_EXIT_UNCONFIRMED",
            "WORKER_EXIT_LATE",
            "LOOPBACK_CLEANUP_UNVERIFIED",
            "PARENT_HANDLE_CLEANUP_UNRESOLVED",
            "WORKER_RESULT_INVALID",
        }
    ),
    "CONTAINMENT_BLOCKED": frozenset(
        {
            "SUPERVISOR_DEADLINE_BEFORE_RELEASE",
            "JOB_CONFIGURATION_FAILED",
            "WORKER_NOT_CREATED",
            "JOB_ASSIGNMENT_FAILED",
            "REQUEST_NOT_DELIVERED",
            "SOURCE_CHANGED_BEFORE_RELEASE",
        }
    ),
    "SOURCE_CHANGED_BEFORE_PROVIDER": frozenset({"SOURCE_CHANGED_BEFORE_PROVIDER"}),
    "SOURCE_CHANGED_DURING_ATTEMPT": frozenset({"SOURCE_CHANGED_DURING_ATTEMPT"}),
    "EVIDENCE_WRITE_FAILURE": frozenset({"ACCOUNT_SCOPE_EVIDENCE_WRITE_FAILED"}),
}
_ACCOUNT_SCOPE_AUTHORITY_SCHEMA: Final = "arch152-pm-account-scope-authority/v2"
_ACCOUNT_SCOPE_EVIDENCE_SCHEMA: Final = "arch152-pm-account-scope-observation/v2"
_ACCOUNT_SCOPE_WIRE_POLICY_VERSION: Final = "account-scope-streamable-http/v2"
_ACCOUNT_SCOPE_RESPONSE_FORMAT: Final = "JSON_AND_BOUNDED_POST_SSE_NO_GET"
_ACCOUNT_SCOPE_RECEIPT_SCHEMA: Final = "arch152-pm-account-scope-completion-receipt/v1"
_ACCOUNT_SCOPE_RECEIPT_ISSUER = object()
_ACCOUNT_SCOPE_MAX_RESPONSE_BYTES: Final = 2_097_152
_ACCOUNT_SCOPE_MAX_SSE_EVENTS: Final = 64
_ACCOUNT_SCOPE_MAX_SSE_LINES: Final = 4_096
_ACCOUNT_SCOPE_MAX_SSE_MESSAGES: Final = 1
_ACCOUNT_SCOPE_DIAGNOSTIC_PHASES: Final = frozenset(
    {
        "NONE",
        "INITIALIZE",
        "INITIALIZED_NOTIFICATION",
        "TOOLS_LIST",
        "GET_ACCOUNTS",
        "GET_PORTFOLIO",
        "GET_EQUITY_POSITIONS",
        "GET_EQUITY_ORDERS",
        "GET_EQUITY_QUOTES",
    }
)
_ACCOUNT_SCOPE_HTTP_STATUS_CLASSES: Final = frozenset(
    {
        "NONE",
        "HTTP_200",
        "HTTP_202",
        "HTTP_204",
        "HTTP_2XX_OTHER",
        "HTTP_3XX",
        "HTTP_400",
        "HTTP_401",
        "HTTP_403",
        "HTTP_404",
        "HTTP_405",
        "HTTP_406",
        "HTTP_415",
        "HTTP_429",
        "HTTP_4XX_OTHER",
        "HTTP_5XX",
        "UNKNOWN",
    }
)
_ACCOUNT_SCOPE_MEDIA_TYPE_CLASSES: Final = frozenset(
    {
        "NONE",
        "JSON",
        "SSE",
        "MISSING",
        "UNSUPPORTED",
        "UNKNOWN",
    }
)
_ACCOUNT_SCOPE_CONTENT_ENCODING_CLASSES: Final = frozenset(
    {
        "NONE",
        "IDENTITY",
        "COMPRESSED_OR_UNSUPPORTED",
        "UNKNOWN",
    }
)
_ACCOUNT_SCOPE_VALIDATION_STAGES: Final = frozenset(
    {
        "NONE",
        "PRE_REQUEST",
        "REQUEST_POLICY",
        "HTTP_TRANSPORT",
        "RESPONSE_STATUS",
        "RESPONSE_HEADERS",
        "RESPONSE_BODY_READ",
        "SSE_DECODE",
        "SSE_FRAMING",
        "JSON_PARSE",
        "JSONRPC_CORRELATION",
        "SESSION_HEADER",
        "PAYLOAD_VALIDATION",
        "COMPLETE",
    }
)
_ACCOUNT_SCOPE_REJECTION_DETAILS: Final = frozenset(
    {
        "NONE",
        "WIRE_POLICY_REJECTED",
        "CREDENTIAL_REJECTED",
        "HTTP_AUTHORIZATION_REJECTED",
        "HTTP_TRANSPORT_ERROR",
        "UNEXPECTED_HTTP_STATUS",
        "NOTIFICATION_NONEMPTY_BODY",
        "MISSING_CONTENT_TYPE",
        "UNSUPPORTED_MEDIA_TYPE",
        "UNSUPPORTED_CONTENT_ENCODING",
        "CONTENT_LENGTH_INVALID",
        "DECLARED_CONTENT_LENGTH_EXCEEDED",
        "RESPONSE_BYTES_EXCEEDED",
        "RESPONSE_STREAM_ERROR",
        "RESPONSE_TIMEOUT",
        "SSE_INVALID_UTF8",
        "SSE_LINE_LIMIT_EXCEEDED",
        "SSE_EVENT_LIMIT_EXCEEDED",
        "SSE_UNSUPPORTED_FIELD",
        "SSE_UNSUPPORTED_EVENT_TYPE",
        "SSE_TRUNCATED_OR_NO_RESPONSE",
        "JSON_PARSE_ERROR",
        "JSONRPC_UNSUPPORTED_SERVER_REQUEST",
        "JSONRPC_UNSUPPORTED_NOTIFICATION",
        "JSONRPC_MALFORMED_ENVELOPE",
        "JSONRPC_ID_MISMATCH",
        "JSONRPC_DUPLICATE_OR_CONFLICTING_RESPONSE",
        "JSONRPC_ERROR_RESPONSE",
        "SESSION_ID_INVALID",
        "SESSION_ID_MISMATCH",
        "TOOLS_LIST_CURSOR_INVALID",
        "TOOL_RESULT_INVALID",
        "DEADLINE_EXCEEDED",
        "SESSION_FAILED",
    }
)
_ACCOUNT_SCOPE_DIAGNOSTIC_COUNT_BASES: Final = frozenset(
    {
        "EXACT_LOCAL_OBSERVED",
        "LOWER_BOUND_SATURATED_LOCAL_OBSERVED",
        "LOWER_BOUND_UNAVAILABLE_WORKER_REPLY",
    }
)
_METADATA_OUTCOME_REASONS: Final = {
    "CAPTURED_FOR_REVIEW": frozenset({"SCHEMAS_CAPTURED_FOR_REVIEW_ONLY"}),
    "SCHEMA_INCOMPLETE": frozenset(
        {"PROVIDER_SCHEMA_INCOMPLETE", "TOOLS_LIST_PAGE_LIMIT_REACHED"}
    ),
    "SCHEMA_MALFORMED": frozenset({"PROVIDER_SCHEMA_MALFORMED"}),
    "AMBIGUOUS": frozenset(
        {
            "OBSERVATION_CANCELLED",
            "PROVIDER_SESSION_OR_LIST_FAILED",
            "METADATA_DEPENDENCY_IMPORT_FAILED",
            "METADATA_SDK_COMPOSITION_FAILED",
            "METADATA_CREDENTIAL_REJECTED",
            "METADATA_HTTP_AUTHORIZATION_REJECTED",
            "METADATA_WIRE_POLICY_REJECTED",
            "METADATA_HTTP_TRANSPORT_FAILED",
            "METADATA_MCP_INITIALIZE_FAILED",
            "METADATA_PAGINATION_FAILED",
            "TOOLS_LIST_REQUEST_DEADLINE_EXCEEDED",
            "TOTAL_DEADLINE_EXCEEDED",
            "SUPERVISOR_DEADLINE_EXCEEDED",
            "JOB_CONFIGURATION_OUTCOME_UNKNOWN",
            "JOB_ASSIGNMENT_OUTCOME_UNKNOWN",
            "REQUEST_DELIVERY_OUTCOME_UNKNOWN",
            "WORKER_CREATION_OUTCOME_UNKNOWN",
            "WORKER_RESUME_OUTCOME_UNKNOWN",
            "WORKER_RESULT_INVALID",
            "WORKER_EXIT_NONZERO",
            "WORKER_EXIT_UNCONFIRMED",
            "WORKER_EXIT_LATE",
            "LOOPBACK_CLEANUP_UNVERIFIED",
            "PARENT_HANDLE_CLEANUP_UNRESOLVED",
        }
    ),
    "CONTAINMENT_BLOCKED": frozenset(
        {
            "SUPERVISOR_DEADLINE_BEFORE_RELEASE",
            "JOB_CONFIGURATION_FAILED",
            "WORKER_NOT_CREATED",
            "JOB_ASSIGNMENT_FAILED",
            "REQUEST_NOT_DELIVERED",
            "SOURCE_CHANGED_BEFORE_RELEASE",
        }
    ),
    "SOURCE_CHANGED_BEFORE_PROVIDER": frozenset({"SOURCE_CHANGED_BEFORE_PROVIDER"}),
    "SOURCE_CHANGED_DURING_ATTEMPT": frozenset({"SOURCE_CHANGED_DURING_ATTEMPT"}),
}


class QualificationAttemptStatus(StrEnum):
    OBSERVED = "OBSERVED"
    SCHEMA_INCOMPLETE = "SCHEMA_INCOMPLETE"
    SCHEMA_MALFORMED = "SCHEMA_MALFORMED"
    READ_INCOMPLETE = "READ_INCOMPLETE"
    SOURCE_AUTHORITY_BLOCKED = "SOURCE_AUTHORITY_BLOCKED"
    SOURCE_CHANGED_BEFORE_PROVIDER = "SOURCE_CHANGED_BEFORE_PROVIDER"
    SOURCE_CHANGED_DURING_ATTEMPT = "SOURCE_CHANGED_DURING_ATTEMPT"
    ATTEMPT_ALREADY_CONSUMED = "ATTEMPT_ALREADY_CONSUMED"
    EVIDENCE_WRITE_FAILURE = "EVIDENCE_WRITE_FAILURE"
    ASYNC_CONTEXT_REJECTED = "ASYNC_CONTEXT_REJECTED"


@dataclass(frozen=True, slots=True)
class QualificationAttemptResult:
    status: QualificationAttemptStatus
    reason: str
    evidence_file: Path | None
    evidence_sha256: str | None


@dataclass(frozen=True, slots=True)
class _SourceIdentity:
    repository: str
    branch: str
    head: str
    tree: str
    origin: str
    remote_feature_head: str
    remote_develop_head: str
    feature_authority: str
    prospective_develop_authority: str
    source_certification_run_id: int | None = None
    retained_source_proof_json: str | None = None


def _source_record(
    source: _SourceIdentity, *, include_metadata_proof: bool = False
) -> dict[str, object]:
    """Serialize the frozen PM2A read schema or the extended metadata schema."""
    material: dict[str, object] = {
        "repository": source.repository,
        "branch": source.branch,
        "head": source.head,
        "tree": source.tree,
        "origin": source.origin,
        "remote_feature_head": source.remote_feature_head,
        "remote_develop_head": source.remote_develop_head,
        "feature_authority": source.feature_authority,
        "prospective_develop_authority": source.prospective_develop_authority,
    }
    if include_metadata_proof:
        material["source_certification_run_id"] = source.source_certification_run_id
        material["retained_source_proof_json"] = source.retained_source_proof_json
    return material


class _AttemptProfileName(StrEnum):
    PM2A_READ = "PM2A_READ"
    PM2A_METADATA = "PM2A_METADATA"
    PM_BROKERAGE_ACCOUNT_SCOPE = "PM_BROKERAGE_ACCOUNT_SCOPE"
    OPERATIONAL_NATIVE_SYNTHETIC = "OPERATIONAL_NATIVE_SYNTHETIC"


@dataclass(frozen=True, slots=True)
class _AttemptProfile:
    name: _AttemptProfileName
    expected_worktree: Path
    expected_branch: str
    feature_ref: str
    attempt_prefix: str
    reservation_schema: str
    requires_account_fingerprint: bool


_PM2A_READ_PROFILE: Final = _AttemptProfile(
    _AttemptProfileName.PM2A_READ,
    _EXPECTED_WORKTREE,
    _EXPECTED_BRANCH,
    _FEATURE_REF,
    "arch152-pm2a-attempt-",
    "arch152-pm2a-attempt-reservation/v1",
    True,
)
_PM2A_METADATA_PROFILE: Final = _AttemptProfile(
    _AttemptProfileName.PM2A_METADATA,
    _EXPECTED_WORKTREE,
    _EXPECTED_BRANCH,
    _FEATURE_REF,
    "arch152-pm2a-metadata-attempt-",
    "arch152-pm2a-metadata-attempt-reservation/v1",
    False,
)
_PM_BROKERAGE_ACCOUNT_SCOPE_PROFILE: Final = _AttemptProfile(
    _AttemptProfileName.PM_BROKERAGE_ACCOUNT_SCOPE,
    _EXPECTED_WORKTREE,
    _EXPECTED_BRANCH,
    _FEATURE_REF,
    "arch152-pm-account-scope-attempt-",
    "arch152-pm-account-scope-attempt-reservation/v1",
    True,
)
_OPERATIONAL_NATIVE_SYNTHETIC_PROFILE: Final = _AttemptProfile(
    _AttemptProfileName.OPERATIONAL_NATIVE_SYNTHETIC,
    _EXPECTED_WORKTREE,
    _EXPECTED_BRANCH,
    _FEATURE_REF,
    "arch152-pm-operational-native-synthetic-",
    "arch152-pm-operational-native-synthetic-reservation/v1",
    False,
)


@dataclass(slots=True)
class _PM2AMetadataAuthoritySession:
    """In-memory attempt-scoped authority session for PM2A metadata checks.

    Never persisted to disk and never reused across attempts or attempt types.
    """

    attempt_id: str
    expected_source_head: str
    expected_source_tree: str
    source_certification_run_id: int
    source: _SourceIdentity
    authority_session: object
    runtime_authority_identity: tuple[object, ...]
    acceptance_deadline_monotonic_ns: int | None = None
    monotonic_ns: Callable[[], int] | None = None
    invalidated_reason: str | None = None

    def invalidate(self, reason: str) -> None:
        self.invalidated_reason = reason
        invalidate_fn = getattr(self.authority_session, "invalidate", None)
        if callable(invalidate_fn):
            invalidate_fn(reason)


@dataclass(frozen=True, slots=True)
class PM2AMetadataColdPreparation:
    """Read-only cold source-proof result before the 60s PM2A metadata timer."""

    status: PM2AMetadataPreparationStatus
    reason: str
    session: _PM2AMetadataAuthoritySession | None


@dataclass(frozen=True, slots=True)
class PM2AMetadataAttemptReservation:
    """Source-bound custody handle for the separately reviewed metadata step."""

    attempt_id: str
    expected_source_head: str
    expected_source_tree: str
    source: _SourceIdentity
    attempt_directory: Path
    attempt_record_sha256: str
    _authority_session: _PM2AMetadataAuthoritySession | None = field(
        default=None, repr=False, compare=False
    )


@dataclass(slots=True)
class _AccountScopeAuthoritySession:
    """One account-scope attempt's private current-source authority session."""

    attempt_id: str
    expected_source_head: str
    expected_source_tree: str
    source_certification_run_id: int
    selected_account_fingerprint: str
    source: _SourceIdentity
    authority_session: object
    runtime_authority_identity: tuple[object, ...]
    acceptance_deadline_monotonic_ns: int | None = None
    monotonic_ns: Callable[[], int] | None = None
    invalidated_reason: str | None = None

    def invalidate(self, reason: str) -> None:
        self.invalidated_reason = reason
        invalidate_fn = getattr(self.authority_session, "invalidate", None)
        if callable(invalidate_fn):
            invalidate_fn(reason)


@dataclass(frozen=True, slots=True)
class PMAccountScopeColdPreparation:
    status: PMAccountScopePreparationStatus
    reason: str
    session: _AccountScopeAuthoritySession | None


@dataclass(frozen=True, slots=True)
class PMAccountScopeAttemptReservation:
    attempt_id: str
    expected_source_head: str
    expected_source_tree: str
    selected_account_fingerprint: str
    source: _SourceIdentity
    attempt_directory: Path
    attempt_record_sha256: str
    _authority_session: _AccountScopeAuthoritySession | None = field(
        default=None, repr=False, compare=False
    )


@dataclass(frozen=True, slots=True)
class PMAccountScopeTransportDiagnostics:
    """Bounded, allowlisted transport diagnostics with zero raw provider text."""

    phase: str = "NONE"
    session_response_validated: bool = False
    http_status_class: str = "NONE"
    media_type_class: str = "NONE"
    content_encoding_class: str = "NONE"
    validation_stage: str = "NONE"
    rejection_detail: str = "NONE"
    count_basis: str = "LOWER_BOUND_UNAVAILABLE_WORKER_REPLY"
    observed_response_bytes: int = 0
    observed_sse_events: int = 0
    observed_sse_messages: int = 0
    json_responses_validated: int = 0
    sse_responses_validated: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "phase": self.phase,
            "session_response_validated": self.session_response_validated,
            "http_status_class": self.http_status_class,
            "media_type_class": self.media_type_class,
            "content_encoding_class": self.content_encoding_class,
            "validation_stage": self.validation_stage,
            "rejection_detail": self.rejection_detail,
            "count_basis": self.count_basis,
            "observed_response_bytes": self.observed_response_bytes,
            "observed_sse_events": self.observed_sse_events,
            "observed_sse_messages": self.observed_sse_messages,
            "json_responses_validated": self.json_responses_validated,
            "sse_responses_validated": self.sse_responses_validated,
        }

    @classmethod
    def from_material(cls, value: object) -> PMAccountScopeTransportDiagnostics:
        expected = {
            "phase",
            "session_response_validated",
            "http_status_class",
            "media_type_class",
            "content_encoding_class",
            "validation_stage",
            "rejection_detail",
            "count_basis",
            "observed_response_bytes",
            "observed_sse_events",
            "observed_sse_messages",
            "json_responses_validated",
            "sse_responses_validated",
        }
        if type(value) is not dict or set(value) != expected:
            raise ValueError("account-scope transport diagnostics fields rejected")
        diagnostics = cls(
            phase=value["phase"],
            session_response_validated=value["session_response_validated"],
            http_status_class=value["http_status_class"],
            media_type_class=value["media_type_class"],
            content_encoding_class=value["content_encoding_class"],
            validation_stage=value["validation_stage"],
            rejection_detail=value["rejection_detail"],
            count_basis=value["count_basis"],
            observed_response_bytes=value["observed_response_bytes"],
            observed_sse_events=value["observed_sse_events"],
            observed_sse_messages=value["observed_sse_messages"],
            json_responses_validated=value["json_responses_validated"],
            sse_responses_validated=value["sse_responses_validated"],
        )
        if not _valid_account_scope_transport_diagnostics(diagnostics):
            raise ValueError("account-scope transport diagnostics values rejected")
        return diagnostics


def _valid_account_scope_transport_diagnostics(value: object) -> bool:
    return (
        type(value) is PMAccountScopeTransportDiagnostics
        and type(value.phase) is str
        and value.phase in _ACCOUNT_SCOPE_DIAGNOSTIC_PHASES
        and type(value.session_response_validated) is bool
        and type(value.http_status_class) is str
        and value.http_status_class in _ACCOUNT_SCOPE_HTTP_STATUS_CLASSES
        and type(value.media_type_class) is str
        and value.media_type_class in _ACCOUNT_SCOPE_MEDIA_TYPE_CLASSES
        and type(value.content_encoding_class) is str
        and value.content_encoding_class in _ACCOUNT_SCOPE_CONTENT_ENCODING_CLASSES
        and type(value.validation_stage) is str
        and value.validation_stage in _ACCOUNT_SCOPE_VALIDATION_STAGES
        and type(value.rejection_detail) is str
        and value.rejection_detail in _ACCOUNT_SCOPE_REJECTION_DETAILS
        and type(value.count_basis) is str
        and value.count_basis in _ACCOUNT_SCOPE_DIAGNOSTIC_COUNT_BASES
        and type(value.observed_response_bytes) is int
        and 0 <= value.observed_response_bytes <= _ACCOUNT_SCOPE_MAX_RESPONSE_BYTES + 1
        and type(value.observed_sse_events) is int
        and 0 <= value.observed_sse_events <= _ACCOUNT_SCOPE_MAX_SSE_EVENTS + 1
        and type(value.observed_sse_messages) is int
        and 0 <= value.observed_sse_messages <= _ACCOUNT_SCOPE_MAX_SSE_MESSAGES + 1
        and type(value.json_responses_validated) is int
        and 0 <= value.json_responses_validated <= 80
        and type(value.sse_responses_validated) is int
        and 0 <= value.sse_responses_validated <= 80
        and value.json_responses_validated + value.sse_responses_validated <= 80
    )


@dataclass(frozen=True, slots=True)
class PMAccountScopeAttemptOutcome:
    """Sanitized account-scope worker facts; never an adoptable observation."""

    status: str
    reason: str
    source_stable: bool
    schema_status: str
    schema_pages: int
    schema_tool_count: int
    tools_list_call_attempts: int
    schema_counts_exact: bool
    account_selection_bound: bool
    raw_response_correlation_status: str
    account_call_attempts: int
    account_responses: int
    portfolio_call_attempts: int
    portfolio_responses: int
    position_call_attempts: int
    position_responses: int
    order_call_attempts: int
    order_responses: int
    quote_call_attempts: int
    quote_responses: int
    read_tool_call_count: int
    read_tool_response_count: int
    request_counts_exact: bool
    account_bound_call_count: int
    account_count: int
    eligible_account_count: int
    position_pages: int
    position_count: int
    order_pages: int
    order_count: int
    quote_call_count: int
    portfolio_values_available: bool | None
    quotes_fresh: bool | None
    portfolio_echo_observed: bool | None
    position_echo_observed: bool | None
    order_echo_observed: bool | None
    position_feed_complete: bool
    order_feed_complete: bool
    containment: PM2AMetadataContainmentFacts | None = None
    transport_diagnostics: PMAccountScopeTransportDiagnostics = field(
        default_factory=PMAccountScopeTransportDiagnostics
    )


class PMAccountScopePreparationStatus(StrEnum):
    READY = "READY"
    SOURCE_AUTHORITY_BLOCKED = "SOURCE_AUTHORITY_BLOCKED"
    ATTEMPT_ALREADY_CONSUMED = "ATTEMPT_ALREADY_CONSUMED"
    RESERVATION_FAILED = "RESERVATION_FAILED"


@dataclass(frozen=True, slots=True)
class PMAccountScopeAttemptPreparation:
    status: PMAccountScopePreparationStatus
    reason: str
    reservation: PMAccountScopeAttemptReservation | None


class PMAccountScopeResultStatus(StrEnum):
    CAPTURED_FOR_REVIEW = "CAPTURED_FOR_REVIEW"
    SCHEMA_INCOMPLETE = "SCHEMA_INCOMPLETE"
    SCHEMA_MALFORMED = "SCHEMA_MALFORMED"
    SCHEMA_MISMATCH = "SCHEMA_MISMATCH"
    AMBIGUOUS = "AMBIGUOUS"
    CONTAINMENT_BLOCKED = "CONTAINMENT_BLOCKED"
    SOURCE_CHANGED_BEFORE_PROVIDER = "SOURCE_CHANGED_BEFORE_PROVIDER"
    SOURCE_CHANGED_DURING_ATTEMPT = "SOURCE_CHANGED_DURING_ATTEMPT"
    EVIDENCE_WRITE_FAILURE = "EVIDENCE_WRITE_FAILURE"


@dataclass(frozen=True, slots=True)
class PMAccountScopeCompletionReceipt:
    attempt_id: str
    evidence_sha256: str
    receipt_sha256: str
    accepted_monotonic_ns: int
    source_verified_monotonic_ns: int
    _issuer: object


@dataclass(frozen=True, slots=True)
class PMAccountScopeAttemptResult:
    status: PMAccountScopeResultStatus
    reason: str
    evidence_file: Path | None
    evidence_sha256: str | None
    receipt_file: Path | None
    receipt_sha256: str | None
    verified_receipt: PMAccountScopeCompletionReceipt | None
    persistence_ms: float | None = None
    transport_diagnostics: PMAccountScopeTransportDiagnostics | None = None


@dataclass(slots=True)
class _SyntheticNativeAuthoritySession:
    """In-memory attempt-scoped authority session for synthetic native checks.

    Never persisted to disk and never reused across attempts.
    """

    attempt_id: str
    expected_source_head: str
    expected_source_tree: str
    source_certification_run_id: int
    source: _SourceIdentity
    authority_session: object
    runtime_authority_identity: tuple[object, ...]
    acceptance_deadline_monotonic_ns: int | None = None
    monotonic_ns: Callable[[], int] | None = None
    invalidated_reason: str | None = None

    def invalidate(self, reason: str) -> None:
        self.invalidated_reason = reason
        invalidate_fn = getattr(self.authority_session, "invalidate", None)
        if callable(invalidate_fn):
            invalidate_fn(reason)


@dataclass(frozen=True, slots=True)
class PMOperationalNativeSyntheticReservation:
    """One-shot source custody for a synthetic-only native containment check."""

    attempt_id: str
    expected_source_head: str
    expected_source_tree: str
    source: _SourceIdentity
    attempt_directory: Path
    attempt_record_sha256: str
    _authority_session: _SyntheticNativeAuthoritySession | None = field(
        default=None, repr=False, compare=False
    )


@dataclass(frozen=True, slots=True)
class PMOperationalNativeSyntheticColdPreparation:
    """Read-only cold source-proof result before the 60s acceptance timer."""

    status: PMOperationalNativeSyntheticPreparationStatus
    reason: str
    session: _SyntheticNativeAuthoritySession | None


class PMOperationalNativeSyntheticPreparationStatus(StrEnum):
    READY = "READY"
    SOURCE_AUTHORITY_BLOCKED = "SOURCE_AUTHORITY_BLOCKED"
    ATTEMPT_ALREADY_CONSUMED = "ATTEMPT_ALREADY_CONSUMED"
    RESERVATION_FAILED = "RESERVATION_FAILED"


@dataclass(frozen=True, slots=True)
class PMOperationalNativeSyntheticPreparation:
    status: PMOperationalNativeSyntheticPreparationStatus
    reason: str
    reservation: PMOperationalNativeSyntheticReservation | None


class PMOperationalNativeSyntheticResultStatus(StrEnum):
    CLEAN_ACCEPTED = "CLEAN_ACCEPTED"
    CONSUMED_AMBIGUOUS = "CONSUMED_AMBIGUOUS"
    CONSUMED_BLOCKED = "CONSUMED_BLOCKED"
    SOURCE_AUTHORITY_BLOCKED = "SOURCE_AUTHORITY_BLOCKED"


_SYNTHETIC_ACCEPTANCE_ISSUER = object()


@dataclass(frozen=True, slots=True)
class PMOperationalNativeSyntheticAcceptance:
    """In-memory parent acceptance; disk evidence cannot reconstruct it."""

    attempt_id: str
    evidence_sha256: str
    receipt_sha256: str
    accepted_monotonic_ns: int
    _issuer: object


@dataclass(frozen=True, slots=True)
class PMOperationalNativeSyntheticResult:
    status: PMOperationalNativeSyntheticResultStatus
    reason: str
    evidence_file: Path | None
    evidence_sha256: str | None
    receipt_file: Path | None
    receipt_sha256: str | None
    acceptance: PMOperationalNativeSyntheticAcceptance | None
    persistence_ms: float | None = None


@dataclass(frozen=True, slots=True)
class PM2AMetadataToolClassification:
    """Closed-schema facts without raw descriptions, values, or provider text."""

    tool_name: str
    input_schema_shape: str
    output_schema_shape: str
    account_argument_status: str
    account_echo_status: str
    cursor_argument_status: str
    cursor_response_status: str


@dataclass(frozen=True, slots=True)
class PM2AMetadataAttemptOutcome:
    """Allowlisted, sanitized terminal facts for a metadata-only attempt."""

    status: str
    reason: str
    source_stable: bool
    oauth_factory_invocation_attempts: int
    session_context_attempts: int
    session_contexts_opened: int
    tools_list_call_attempts: int
    tools_list_pages_received: int
    total_deadline_seconds: float
    per_request_deadline_seconds: float
    schema_qualification: CurrentReadSchemaQualification | None
    tool_classifications: tuple[PM2AMetadataToolClassification, ...]
    containment: PM2AMetadataContainmentFacts | None = None
    provider_attempts_complete: bool = True


class PM2AMetadataWorkerCreationStatus(StrEnum):
    NOT_ATTEMPTED = "NOT_ATTEMPTED"
    SUSPENDED = "SUSPENDED"
    NOT_CREATED = "NOT_CREATED"
    UNKNOWN = "UNKNOWN"


class PM2AMetadataJobAssignmentStatus(StrEnum):
    NOT_ATTEMPTED = "NOT_ATTEMPTED"
    ASSIGNED = "ASSIGNED"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"


class PM2AMetadataRequestDeliveryStatus(StrEnum):
    NOT_ATTEMPTED = "NOT_ATTEMPTED"
    DELIVERED = "DELIVERED"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"


class PM2AMetadataProcessExitStatus(StrEnum):
    NOT_CREATED = "NOT_CREATED"
    EXITED_ZERO = "EXITED_ZERO"
    EXITED_NONZERO = "EXITED_NONZERO"
    UNCONFIRMED = "UNCONFIRMED"


class PM2AMetadataLoopbackCleanupStatus(StrEnum):
    NOT_STARTED = "NOT_STARTED"
    NOT_REQUIRED = "NOT_REQUIRED"
    VERIFIED_CLOSED = "VERIFIED_CLOSED"
    UNRESOLVED = "UNRESOLVED"


class PM2AMetadataParentCleanupStatus(StrEnum):
    NOT_STARTED = "NOT_STARTED"
    COMPLETE = "COMPLETE"
    FAILED = "FAILED"
    UNRESOLVED = "UNRESOLVED"


@dataclass(frozen=True, slots=True)
class PM2AMetadataContainmentFacts:
    """Allowlisted parent/worker lifecycle facts for the C containment path."""

    worker_creation: PM2AMetadataWorkerCreationStatus
    job_assignment: PM2AMetadataJobAssignmentStatus
    request_delivery: PM2AMetadataRequestDeliveryStatus
    resume_attempts: int
    process_exit: PM2AMetadataProcessExitStatus
    process_exit_before_deadline: bool | None
    loopback_cleanup: PM2AMetadataLoopbackCleanupStatus
    parent_cleanup: PM2AMetadataParentCleanupStatus
    worker_claim_sha256: str | None = None
    browser_termination: str = "NOT_CLAIMED"


class PM2AMetadataPreparationStatus(StrEnum):
    READY = "READY"
    SOURCE_AUTHORITY_BLOCKED = "SOURCE_AUTHORITY_BLOCKED"
    ATTEMPT_ALREADY_CONSUMED = "ATTEMPT_ALREADY_CONSUMED"
    RESERVATION_FAILED = "RESERVATION_FAILED"


@dataclass(frozen=True, slots=True)
class PM2AMetadataAttemptPreparation:
    status: PM2AMetadataPreparationStatus
    reason: str
    reservation: PM2AMetadataAttemptReservation | None


@dataclass(slots=True)
class _AttemptCounts:
    oauth_factory_attempts: int = 0
    mcp_session_open_attempts: int = 0
    tools_list_call_attempts: int = 0
    tools_list_pages_received: int = 0
    read_tool_invocation_counts: dict[str, int] = field(
        default_factory=lambda: dict.fromkeys(READ_TOOLS, 0)
    )
    observed_account_count: int | None = None
    eligible_account_count: int | None = None
    position_page_attempts: int = 0
    position_pages_received: int = 0
    position_rows_received: int = 0
    order_page_attempts: int = 0
    order_pages_received: int = 0
    order_rows_received: int = 0

    def schema_event(self, name: str) -> None:
        if name == "oauth_factory":
            self.oauth_factory_attempts += 1
        elif name == "mcp_session":
            self.mcp_session_open_attempts += 1
        elif name == "tools_list_call":
            self.tools_list_call_attempts += 1
        elif name == "tools_list_page":
            self.tools_list_pages_received += 1


class _CountingReadBoundary:
    """Count safe row/page facts while delegating only the current read API."""

    __slots__ = ("_read", "_counts")

    def __init__(self, read: object, counts: _AttemptCounts) -> None:
        self._read = read
        self._counts = counts

    def __enter__(self) -> _CountingReadBoundary:
        enter = getattr(self._read, "__enter__", None)
        if callable(enter):
            enter()
        return self

    def __exit__(self, exc_type, exc, traceback) -> bool:
        leave = getattr(self._read, "__exit__", None)
        return bool(leave(exc_type, exc, traceback)) if callable(leave) else False

    def get_accounts(self) -> Mapping[str, object]:
        self._counts.read_tool_invocation_counts["get_accounts"] += 1
        payload = self._read.get_accounts()
        try:
            rows = data(payload).get("accounts")
            if isinstance(rows, list):
                self._counts.observed_account_count = len(rows)
            candidates = account_candidates(payload)
            self._counts.eligible_account_count = sum(
                1 for item in candidates if item.eligible
            )
        except Exception:
            pass
        return payload

    def get_portfolio(self, arguments: Mapping[str, object]) -> Mapping[str, object]:
        self._counts.read_tool_invocation_counts["get_portfolio"] += 1
        return self._read.get_portfolio(arguments)

    def get_equity_positions(
        self, arguments: Mapping[str, object]
    ) -> Mapping[str, object]:
        self._counts.read_tool_invocation_counts["get_equity_positions"] += 1
        self._counts.position_page_attempts += 1
        payload = self._read.get_equity_positions(arguments)
        self._count_rows(payload, "positions")
        return payload

    def get_equity_quotes(
        self, arguments: Mapping[str, object]
    ) -> Mapping[str, object]:
        self._counts.read_tool_invocation_counts["get_equity_quotes"] += 1
        return self._read.get_equity_quotes(arguments)

    def get_equity_orders(
        self, arguments: Mapping[str, object]
    ) -> Mapping[str, object]:
        self._counts.read_tool_invocation_counts["get_equity_orders"] += 1
        self._counts.order_page_attempts += 1
        payload = self._read.get_equity_orders(arguments)
        self._count_rows(payload, "orders")
        return payload

    def _count_rows(self, payload: Mapping[str, object], key: str) -> None:
        if key == "positions":
            self._counts.position_pages_received += 1
        else:
            self._counts.order_pages_received += 1
        try:
            rows = data(payload).get(key)
        except Exception:
            return
        if isinstance(rows, list):
            if key == "positions":
                self._counts.position_rows_received += len(rows)
            else:
                self._counts.order_rows_received += len(rows)


def run_pm2a_qualification_attempt(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    selected_account_fingerprint: str,
    oauth_factory: Callable[[], object],
) -> QualificationAttemptResult:
    """Explicitly run one schema-first, read-only attempt and preserve evidence.

    The attempt ID selects one immutable directory below ``F:\\AI\\temp``.
    The source is admitted before reservation and checked again after the
    reservation, immediately before any OAuth/provider operation. Incomplete
    or malformed schemas terminate before a read tool can be invoked.
    """
    if not isinstance(attempt_id, str) or _ATTEMPT_ID.fullmatch(attempt_id) is None:
        raise ValueError("attempt_id must be 32 lowercase hexadecimal characters")
    if not callable(oauth_factory):
        raise TypeError("oauth_factory must be callable")
    if (
        not isinstance(expected_source_head, str)
        or _OBJECT_ID.fullmatch(expected_source_head) is None
        or not isinstance(expected_source_tree, str)
        or _OBJECT_ID.fullmatch(expected_source_tree) is None
    ):
        raise ValueError("expected source HEAD and tree must be lowercase Git IDs")
    if (
        not isinstance(selected_account_fingerprint, str)
        or _FINGERPRINT.fullmatch(selected_account_fingerprint) is None
    ):
        raise ValueError("selected_account_fingerprint must be a SHA-256 fingerprint")
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        return QualificationAttemptResult(
            QualificationAttemptStatus.ASYNC_CONTEXT_REJECTED,
            "ASYNC_CONTEXT_REJECTED",
            None,
            None,
        )

    try:
        source = _capture_source_identity()
    except Exception:
        return QualificationAttemptResult(
            QualificationAttemptStatus.SOURCE_AUTHORITY_BLOCKED,
            "SOURCE_AUTHORITY_BLOCKED",
            None,
            None,
        )
    if source.head != expected_source_head or source.tree != expected_source_tree:
        return QualificationAttemptResult(
            QualificationAttemptStatus.SOURCE_AUTHORITY_BLOCKED,
            "REVIEWED_SOURCE_MISMATCH",
            None,
            None,
        )

    try:
        attempt_dir, attempt_record_sha256 = _reserve_attempt(
            attempt_id,
            source,
            expected_source_head=expected_source_head,
            expected_source_tree=expected_source_tree,
            selected_account_fingerprint=selected_account_fingerprint,
        )
    except FileExistsError:
        return QualificationAttemptResult(
            QualificationAttemptStatus.ATTEMPT_ALREADY_CONSUMED,
            "ATTEMPT_ALREADY_CONSUMED",
            None,
            None,
        )
    except Exception:
        return QualificationAttemptResult(
            QualificationAttemptStatus.EVIDENCE_WRITE_FAILURE,
            "ATTEMPT_RESERVATION_FAILED",
            None,
            None,
        )

    counts = _AttemptCounts()
    status = QualificationAttemptStatus.SOURCE_CHANGED_BEFORE_PROVIDER
    reason = "SOURCE_CHANGED_BEFORE_PROVIDER"
    schema_result: CurrentReadSchemaQualification | None = None
    observation: PortfolioObservation | None = None
    observation_error: str | None = None
    try:
        try:
            current_source = _capture_source_identity()
        except Exception:
            raise _SourceChanged from None
        if current_source != source:
            raise _SourceChanged
        schema_result = asyncio.run(
            qualify_current_read_provider(oauth_factory, on_attempt=counts.schema_event)
        )
        if schema_result.status is SchemaQualificationStatus.INCOMPLETE:
            status = QualificationAttemptStatus.SCHEMA_INCOMPLETE
            reason = "PROVIDER_SCHEMA_INCOMPLETE"
        elif schema_result.status is SchemaQualificationStatus.MALFORMED:
            status = QualificationAttemptStatus.SCHEMA_MALFORMED
            reason = "PROVIDER_SCHEMA_MALFORMED"
        elif not _schema_supports_current_read_surface(schema_result):
            status = QualificationAttemptStatus.SCHEMA_INCOMPLETE
            reason = "CURRENT_READ_SCHEMA_INSUFFICIENT"
        else:
            try:
                current_source = _capture_source_identity()
            except Exception:
                raise _SourceChanged from None
            if current_source != source:
                raise _SourceChanged
            transport = _make_read_transport(oauth_factory)
            boundary = _CountingReadBoundary(transport, counts)
            try:
                observation = observe_robinhood_portfolio(
                    boundary,
                    observed_at=datetime.now(UTC),
                    selected_account_fingerprint=selected_account_fingerprint,
                )
                status = QualificationAttemptStatus.OBSERVED
                reason = "OBSERVATION_RETURNED"
            except PortfolioObservationError as exc:
                status = QualificationAttemptStatus.READ_INCOMPLETE
                reason = _safe_reason(exc.code, "READ_OPERATION_INCOMPLETE")
                if exc.condition is not None:
                    observation_error = exc.condition.value
            finally:
                _merge_transport_counts(counts, transport)
    except _SourceChanged:
        status = (
            QualificationAttemptStatus.SOURCE_CHANGED_DURING_ATTEMPT
            if schema_result is not None
            else QualificationAttemptStatus.SOURCE_CHANGED_BEFORE_PROVIDER
        )
        reason = status.value
    except Exception:
        status = QualificationAttemptStatus.READ_INCOMPLETE
        reason = "QUALIFICATION_OPERATION_FAILED"

    try:
        source_recheck = _capture_source_identity()
        source_stable = (
            source_recheck == source
            and source_recheck.head == expected_source_head
            and source_recheck.tree == expected_source_tree
        )
    except Exception:
        source_recheck = None
        source_stable = False
    if not source_stable:
        status = QualificationAttemptStatus.SOURCE_CHANGED_DURING_ATTEMPT
        reason = "SOURCE_CHANGED_DURING_ATTEMPT"

    evidence = _evidence_material(
        attempt_id=attempt_id,
        expected_source_head=expected_source_head,
        expected_source_tree=expected_source_tree,
        source=source,
        source_stable=source_stable,
        status=status,
        reason=reason,
        attempt_record_sha256=attempt_record_sha256,
        selected_account_fingerprint=selected_account_fingerprint,
        schema_result=schema_result,
        observation=observation,
        observation_error=observation_error,
        counts=counts,
    )
    try:
        path, digest = _write_once(attempt_dir / "evidence.json", evidence)
    except Exception:
        return QualificationAttemptResult(
            QualificationAttemptStatus.EVIDENCE_WRITE_FAILURE,
            "EVIDENCE_WRITE_FAILURE",
            None,
            None,
        )
    return QualificationAttemptResult(status, reason, path, digest)


class _SourceChanged(RuntimeError):
    pass


def _capture_source_identity(
    profile: _AttemptProfile = _PM2A_READ_PROFILE,
    *,
    source_certification_run_id: int | None = None,
    authority_session: object | None = None,
    deadline_monotonic_ns: int | None = None,
    monotonic_ns: Callable[[], int] | None = None,
) -> _SourceIdentity:
    root = Path(_git_text(_REPO_ROOT, "rev-parse", "--show-toplevel")).resolve(
        strict=True
    )
    branch = _git_text(_REPO_ROOT, "branch", "--show-current")
    head = _git_text(_REPO_ROOT, "rev-parse", "--verify", "HEAD").lower()
    tree = _git_text(_REPO_ROOT, "show", "-s", "--format=%T", "HEAD").lower()
    porcelain = _git_text(
        _REPO_ROOT, "status", "--porcelain=v1", "--untracked-files=all"
    )
    origin = _git_text(_REPO_ROOT, "remote", "get-url", "origin")
    if (
        root != profile.expected_worktree
        or branch != profile.expected_branch
        or origin != _EXPECTED_ORIGIN
        or porcelain
        or _OBJECT_ID.fullmatch(head) is None
        or _OBJECT_ID.fullmatch(tree) is None
    ):
        raise _SourceChanged
    remote = _git_text(
        _REPO_ROOT,
        "ls-remote",
        "--refs",
        "origin",
        profile.feature_ref,
        _DEVELOP_REF,
    )
    refs: dict[str, str] = {}
    for line in remote.splitlines():
        parts = line.split("\t")
        if len(parts) != 2 or parts[1] in refs:
            raise _SourceChanged
        refs[parts[1]] = parts[0].lower()
    feature_head = refs.get(profile.feature_ref)
    develop_head = refs.get(_DEVELOP_REF)
    if (
        set(refs) != {profile.feature_ref, _DEVELOP_REF}
        or feature_head != head
        or _OBJECT_ID.fullmatch(develop_head or "") is None
        or _git_status(_REPO_ROOT, "merge-base", "--is-ancestor", develop_head, head)
        != 0
    ):
        raise _SourceChanged

    from scripts import checkpoint_runner as runner
    from scripts import current_source_authority

    def bounded_authority_call(call: Callable[[], object]) -> object:
        if deadline_monotonic_ns is None:
            return call()
        if monotonic_ns is None:
            raise _SourceChanged

        with runner.bounded_git_io(deadline_monotonic_ns, monotonic_ns):
            value = call()
        now = _native_monotonic_value(monotonic_ns)
        if now is None or now >= deadline_monotonic_ns:
            raise _SourceChanged
        return value

    retained_source_proof_json = None
    if profile.name in {
        _AttemptProfileName.PM2A_METADATA,
        _AttemptProfileName.PM_BROKERAGE_ACCOUNT_SCOPE,
        _AttemptProfileName.OPERATIONAL_NATIVE_SYNTHETIC,
    }:
        retained_proof_kwargs = {}
        if deadline_monotonic_ns is not None:
            retained_proof_kwargs = {
                "deadline_monotonic_ns": deadline_monotonic_ns,
                "monotonic_ns": monotonic_ns,
            }
        retained_source_proof_json = _retained_pm_metadata_source_proof(
            root,
            current_head=head,
            current_tree=tree,
            source_certification_run_id=source_certification_run_id,
            **retained_proof_kwargs,
        )

    if Path(current_source_authority.__file__).resolve().parents[1] != root:
        raise _SourceChanged
    session_kwargs = (
        {"session": authority_session} if authority_session is not None else {}
    )
    if retained_source_proof_json is None:
        feature = bounded_authority_call(
            lambda: current_source_authority.evaluate_source_authority(
                _REPO_ROOT,
                publication_context=current_source_authority.PublicationContext.FEATURE,
                **session_kwargs,
            )
        )
    else:
        specs = runner._checkpoint_specs()
        required_feature_checkpoints = (
            runner.ARCH152_PM1_NAME,
            runner.ARCH152_PM2D_B1_NAME,
            runner.ARCH152_PM_PAR2_NAME,
        )
        feature = bounded_authority_call(
            lambda: current_source_authority.evaluate_source_authority(
                root,
                publication_context=current_source_authority.PublicationContext.FEATURE,
                checkpoints=tuple(specs[name] for name in required_feature_checkpoints),
                **session_kwargs,
            )
        )
    prospective = bounded_authority_call(
        lambda: current_source_authority.evaluate_source_authority(
            root,
            publication_context=current_source_authority.PublicationContext.PROSPECTIVE_DEVELOP,
            **session_kwargs,
        )
    )
    if (
        not feature.passed
        or not prospective.passed
        or feature.head != head
        or feature.tree != tree
        or prospective.head != head
        or prospective.tree != tree
    ):
        raise _SourceChanged
    if profile.name in {
        _AttemptProfileName.PM2A_METADATA,
        _AttemptProfileName.PM_BROKERAGE_ACCOUNT_SCOPE,
        _AttemptProfileName.OPERATIONAL_NATIVE_SYNTHETIC,
    }:
        refs_after = _git_text(
            root,
            "ls-remote",
            "--refs",
            "origin",
            profile.feature_ref,
            _DEVELOP_REF,
        )
        if refs_after != remote:
            raise _SourceChanged
    final_state = _git_text(root, "status", "--porcelain=v1", "--untracked-files=all")
    if (
        _git_text(root, "rev-parse", "--verify", "HEAD").lower() != head
        or _git_text(root, "show", "-s", "--format=%T", "HEAD").lower() != tree
        or final_state
        or _git_text(root, "remote", "get-url", "origin") != origin
    ):
        raise _SourceChanged
    return _SourceIdentity(
        str(root),
        branch,
        head,
        tree,
        origin,
        feature_head,
        develop_head,
        "PASS",
        "PASS",
        source_certification_run_id,
        retained_source_proof_json,
    )


def _retained_pm_metadata_source_proof(
    root: Path,
    *,
    current_head: str,
    current_tree: str,
    source_certification_run_id: int | None,
    deadline_monotonic_ns: int | None = None,
    monotonic_ns: Callable[[], int] | None = None,
) -> str:
    """Bind current FEATURE authority to one exact hosted FULL source range."""
    if type(source_certification_run_id) is not int or source_certification_run_id <= 0:
        raise _SourceChanged
    from scripts import checkpoint_runner as runner
    from scripts import develop_reuse_successor as reuse

    def bounded_runner_call(call: Callable[[], object]) -> object:
        if deadline_monotonic_ns is None:
            return call()
        if monotonic_ns is None:
            raise _SourceChanged
        with runner.bounded_git_io(deadline_monotonic_ns, monotonic_ns):
            result = call()
        now = _native_monotonic_value(monotonic_ns)
        if now is None or now >= deadline_monotonic_ns:
            raise _SourceChanged
        return result

    def bounded_lookup(endpoint: str) -> object:
        timeout_seconds = 30.0
        if deadline_monotonic_ns is not None:
            if monotonic_ns is None:
                raise _SourceChanged
            now = _native_monotonic_value(monotonic_ns)
            if now is None or now >= deadline_monotonic_ns:
                raise _SourceChanged
            timeout_seconds = min(
                timeout_seconds, (deadline_monotonic_ns - now) / 1_000_000_000
            )
        if deadline_monotonic_ns is None:
            result = runner._github_ci_source_static_lookup(endpoint)
        else:
            result = runner._github_ci_source_static_lookup(
                endpoint, timeout_seconds=timeout_seconds
            )
        if deadline_monotonic_ns is not None:
            now = _native_monotonic_value(monotonic_ns)
            if now is None or now >= deadline_monotonic_ns:
                raise _SourceChanged
        return result

    route_proof = bounded_runner_call(
        lambda: reuse.verify_exact_feature_full_run(
            bounded_lookup,
            repo_root=root,
            repository=runner.SOURCE_REPOSITORY,
            run_id=source_certification_run_id,
            expected_branch=runner.ARCH152_PM2D_B1_BRANCH,
            runner=runner,
        )
    )
    route = route_proof.get("publication_route")
    if (
        type(route) is not dict
        or route.get("checkpoint") != runner.ARCH152_PM_PAR2_NAME
        or route.get("profile") != "full"
        or type(route.get("range")) is not dict
        or type(route.get("artifact_id")) is not int
        or route["artifact_id"] <= 0
    ):
        raise _SourceChanged
    publication_range = bounded_runner_call(
        lambda: runner.range_from_git_objects(root, route["range"])
    )
    if (
        publication_range.head != route_proof.get("head")
        or publication_range.tree != route_proof.get("tree")
        or publication_range.branch != runner.ARCH152_PM2D_B1_BRANCH
        or publication_range.source != "GITHUB_PUSH"
        or not publication_range.changed_paths
    ):
        raise _SourceChanged
    if (
        current_head == publication_range.head
        and current_tree != publication_range.tree
    ):
        raise _SourceChanged
    requires_authenticated_coverage = bounded_runner_call(
        lambda: reuse.source_requires_authenticated_active_coverage(
            root, publication_range.head, expected_tree=publication_range.tree
        )
    )
    active_coverage_evidence = route_proof.get("active_coverage_evidence")
    if requires_authenticated_coverage and type(active_coverage_evidence) is not dict:
        raise _SourceChanged

    suffix: list[dict[str, object]] = []
    if current_head != publication_range.head:
        if (
            _git_status(
                root,
                "merge-base",
                "--is-ancestor",
                publication_range.head,
                current_head,
            )
            != 0
        ):
            raise _SourceChanged
        suffix_commits = _git_text(
            root,
            "rev-list",
            "--ancestry-path",
            "--max-count=33",
            f"{publication_range.head}..{current_head}",
        ).splitlines()
        if not suffix_commits or len(suffix_commits) > 32:
            raise _SourceChanged
        suffix, suffix_digest = bounded_runner_call(
            lambda: reuse._docs_suffix(
                root,
                runner,
                candidate=publication_range.head,
                head=current_head,
            )
        )
        if (
            not suffix
            or len(suffix) > 32
            or {item.get("commit") for item in suffix} != set(suffix_commits)
        ):
            raise _SourceChanged
    else:
        suffix_digest = hashlib.sha256(b"[]").hexdigest()

    state = bounded_runner_call(lambda: runner._git_state(root))
    if state.get("head") != current_head or state.get("tree") != current_tree:
        raise _SourceChanged
    proof_record = {
        "schema": (
            "arch152-pm-par7-retained-source-proof/v2"
            if requires_authenticated_coverage
            else "arch152-pm-par7-retained-source-proof/v1"
        ),
        "repository": route_proof["repository"],
        "repository_id": route_proof["repository_id"],
        "branch": route_proof["branch"],
        "run_id": route_proof["run_id"],
        "run_attempt": route_proof["run_attempt"],
        "artifact_id": route["artifact_id"],
        "checkpoint": route_proof["checkpoint"],
        "profile": route_proof["profile"],
        "certified_head": publication_range.head,
        "certified_tree": publication_range.tree,
        "publication_range": publication_range.to_record(),
        "current_head": current_head,
        "current_tree": current_tree,
        "docs_only_descendants": suffix,
        "docs_only_path_digest": suffix_digest,
    }
    if type(active_coverage_evidence) is dict:
        proof_record["active_coverage_evidence"] = active_coverage_evidence
    encoded = json.dumps(
        proof_record, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    )
    if len(encoded.encode("ascii")) > 12_000:
        raise _SourceChanged
    return encoded


def _reserve_attempt(
    attempt_id: str,
    source: _SourceIdentity,
    *,
    expected_source_head: str,
    expected_source_tree: str,
    selected_account_fingerprint: str,
) -> tuple[Path, str]:
    return _reserve_profile_attempt(
        profile=_PM2A_READ_PROFILE,
        attempt_id=attempt_id,
        source=source,
        expected_source_head=expected_source_head,
        expected_source_tree=expected_source_tree,
        selected_account_fingerprint=selected_account_fingerprint,
    )


class _AttemptReservationDeadlineExpired(Exception):
    pass


def _reserve_profile_attempt(
    *,
    profile: _AttemptProfile,
    attempt_id: str,
    source: _SourceIdentity,
    expected_source_head: str,
    expected_source_tree: str,
    selected_account_fingerprint: str | None = None,
    pre_create_check: Callable[[], bool] | None = None,
) -> tuple[Path, str]:
    if profile.requires_account_fingerprint != (
        selected_account_fingerprint is not None
    ):
        raise ValueError("attempt profile facts rejected")
    if (
        selected_account_fingerprint is not None
        and _FINGERPRINT.fullmatch(selected_account_fingerprint) is None
    ):
        raise ValueError("account fingerprint rejected")
    root = _resolve_attempt_root()
    directory = root / f"{profile.attempt_prefix}{attempt_id}"
    if pre_create_check is not None and not pre_create_check():
        raise _AttemptReservationDeadlineExpired
    directory.mkdir()
    material: dict[str, object] = {
        "schema": profile.reservation_schema,
        "attempt_id": attempt_id,
        "expected_source_head": expected_source_head,
        "expected_source_tree": expected_source_tree,
        "consumption": "CONSUMED_ON_RESERVATION",
        "source": _source_record(
            source,
            include_metadata_proof=profile.name
            in {
                _AttemptProfileName.PM2A_METADATA,
                _AttemptProfileName.PM_BROKERAGE_ACCOUNT_SCOPE,
                _AttemptProfileName.OPERATIONAL_NATIVE_SYNTHETIC,
            },
        ),
        "reserved_at_utc": datetime.now(UTC).isoformat(),
    }
    if selected_account_fingerprint is not None:
        material["selected_account_fingerprint"] = selected_account_fingerprint
    if profile.name is _AttemptProfileName.PM_BROKERAGE_ACCOUNT_SCOPE:
        material["account_scope_authority"] = _account_scope_authority_material()
    _, digest = _write_once(directory / "attempt.json", material)
    return directory, digest


def _account_scope_authority_material() -> dict[str, object]:
    return {
        "schema": _ACCOUNT_SCOPE_AUTHORITY_SCHEMA,
        "profile": "PM_BROKERAGE_ACCOUNT_SCOPE",
        "schema_baseline_attempt_id": _ACCOUNT_SCOPE_SCHEMA_BASELINE_ATTEMPT_ID,
        "schema_baseline_packet_evidence_sha256": (
            _ACCOUNT_SCOPE_SCHEMA_BASELINE_PACKET_EVIDENCE_SHA256
        ),
        "schema_fingerprints": {
            name: {"input": pair[0], "output": pair[1]}
            for name, pair in _ACCOUNT_SCOPE_SCHEMA_FINGERPRINTS
        },
        "wire_policy": {
            "wire_policy_version": _ACCOUNT_SCOPE_WIRE_POLICY_VERSION,
            "read_tools": [
                "get_accounts",
                "get_portfolio",
                "get_equity_positions",
                "get_equity_orders",
                "get_equity_quotes",
            ],
            "response_format": _ACCOUNT_SCOPE_RESPONSE_FORMAT,
            "sse": "BOUNDED_POST_RESPONSE_ONLY",
            "standalone_get_stream": "REJECTED",
            "last_event_id": "REJECTED",
            "resumption": "REJECTED",
            "automatic_retry": False,
            "maximum_response_bytes": _ACCOUNT_SCOPE_MAX_RESPONSE_BYTES,
            "maximum_sse_events": _ACCOUNT_SCOPE_MAX_SSE_EVENTS,
            "maximum_sse_lines": _ACCOUNT_SCOPE_MAX_SSE_LINES,
            "maximum_sse_messages_per_response": _ACCOUNT_SCOPE_MAX_SSE_MESSAGES,
        },
        "deadlines_seconds": {
            "cold_source_preparation": 120,
            "acceptance": 60,
            "per_request": 10,
        },
        "limits": {
            "metadata_pages": 20,
            "account_rows": 100,
            "position_pages": 3,
            "position_rows": 1000,
            "order_pages": 3,
            "order_rows": 300,
            "quote_symbols_per_request": 20,
            "quote_calls": 50,
            "read_tool_calls": 58,
            "sessions": 1,
        },
        "scope_disposition": {
            "provider_order_scope": "CURRENT_PROVIDER_ORDER_SCOPE_UNQUALIFIED",
            "independent_account_corroboration": "NOT_PERFORMED",
            "advanced_orders": "UNKNOWN_OUT_OF_SCOPE",
            "operational_account_exposure": "UNQUALIFIED",
            "adoptable": False,
        },
    }


def prepare_pm2a_metadata_cold_source(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    source_certification_run_id: int,
    preparation_deadline_monotonic_ns: int,
    monotonic_ns: Callable[[], int],
) -> PM2AMetadataColdPreparation:
    """Read-only cold source proof bounded separately from 60s PM2A acceptance."""
    if not isinstance(attempt_id, str) or _ATTEMPT_ID.fullmatch(attempt_id) is None:
        raise ValueError("attempt_id must be 32 lowercase hexadecimal characters")
    if (
        not isinstance(expected_source_head, str)
        or _OBJECT_ID.fullmatch(expected_source_head) is None
        or not isinstance(expected_source_tree, str)
        or _OBJECT_ID.fullmatch(expected_source_tree) is None
        or type(source_certification_run_id) is not int
        or source_certification_run_id <= 0
        or type(preparation_deadline_monotonic_ns) is not int
        or preparation_deadline_monotonic_ns <= 0
        or not callable(monotonic_ns)
    ):
        raise ValueError("PM2A metadata cold preparation inputs rejected")

    def within_prep() -> bool:
        now = _native_monotonic_value(monotonic_ns)
        return now is not None and now < preparation_deadline_monotonic_ns

    if not within_prep():
        return PM2AMetadataColdPreparation(
            PM2AMetadataPreparationStatus.SOURCE_AUTHORITY_BLOCKED,
            "PREPARATION_DEADLINE_EXCEEDED",
            None,
        )

    from scripts import checkpoint_runner as runner
    from scripts import current_source_authority

    authority_session = current_source_authority.SourceAuthorityEvaluationSession()
    try:
        with _bounded_native_git_io(preparation_deadline_monotonic_ns, monotonic_ns):
            with runner.bounded_git_io(preparation_deadline_monotonic_ns, monotonic_ns):
                source = _capture_source_identity(
                    _PM2A_METADATA_PROFILE,
                    source_certification_run_id=source_certification_run_id,
                    authority_session=authority_session,
                    deadline_monotonic_ns=preparation_deadline_monotonic_ns,
                    monotonic_ns=monotonic_ns,
                )
                runtime_identity = current_source_authority._runtime_authority_identity(
                    Path(source.repository)
                )
    except Exception:
        authority_session.invalidate("cold source authority preparation failed")
        return PM2AMetadataColdPreparation(
            PM2AMetadataPreparationStatus.SOURCE_AUTHORITY_BLOCKED,
            "SOURCE_AUTHORITY_BLOCKED",
            None,
        )
    if source.head != expected_source_head or source.tree != expected_source_tree:
        authority_session.invalidate("cold source head/tree mismatch")
        return PM2AMetadataColdPreparation(
            PM2AMetadataPreparationStatus.SOURCE_AUTHORITY_BLOCKED,
            "REVIEWED_SOURCE_MISMATCH",
            None,
        )
    if not within_prep():
        authority_session.invalidate("cold preparation deadline exceeded")
        return PM2AMetadataColdPreparation(
            PM2AMetadataPreparationStatus.SOURCE_AUTHORITY_BLOCKED,
            "PREPARATION_DEADLINE_EXCEEDED",
            None,
        )
    session = _PM2AMetadataAuthoritySession(
        attempt_id=attempt_id,
        expected_source_head=expected_source_head,
        expected_source_tree=expected_source_tree,
        source_certification_run_id=source_certification_run_id,
        source=source,
        authority_session=authority_session,
        runtime_authority_identity=runtime_identity,
    )
    return PM2AMetadataColdPreparation(
        PM2AMetadataPreparationStatus.READY,
        "READY",
        session,
    )


def _revalidate_pm2a_metadata_authority_session(
    session: _PM2AMetadataAuthoritySession,
    *,
    deadline_monotonic_ns: int | None = None,
    monotonic_ns: Callable[[], int] | None = None,
) -> _SourceIdentity:
    return _revalidate_attempt_authority_session(
        session,
        expected_session_type=_PM2AMetadataAuthoritySession,
        profile=_PM2A_METADATA_PROFILE,
        deadline_monotonic_ns=deadline_monotonic_ns,
        monotonic_ns=monotonic_ns,
    )


def prepare_pm_account_scope_cold_source(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    source_certification_run_id: int,
    selected_account_fingerprint: str,
    preparation_deadline_monotonic_ns: int,
    monotonic_ns: Callable[[], int],
) -> PMAccountScopeColdPreparation:
    """Read-only source proof for one separately named account-scope attempt."""
    if type(attempt_id) is not str or _ATTEMPT_ID.fullmatch(attempt_id) is None:
        raise ValueError("account-scope attempt ID rejected")
    if (
        type(expected_source_head) is not str
        or _OBJECT_ID.fullmatch(expected_source_head) is None
        or type(expected_source_tree) is not str
        or _OBJECT_ID.fullmatch(expected_source_tree) is None
        or type(source_certification_run_id) is not int
        or source_certification_run_id <= 0
        or type(selected_account_fingerprint) is not str
        or _FINGERPRINT.fullmatch(selected_account_fingerprint) is None
        or type(preparation_deadline_monotonic_ns) is not int
        or preparation_deadline_monotonic_ns <= 0
        or not callable(monotonic_ns)
    ):
        raise ValueError("account-scope cold source inputs rejected")

    def within_prep() -> bool:
        now = _native_monotonic_value(monotonic_ns)
        return now is not None and now < preparation_deadline_monotonic_ns

    if not within_prep():
        return PMAccountScopeColdPreparation(
            PMAccountScopePreparationStatus.SOURCE_AUTHORITY_BLOCKED,
            "PREPARATION_DEADLINE_EXCEEDED",
            None,
        )
    from scripts import checkpoint_runner as runner
    from scripts import current_source_authority

    authority_session = current_source_authority.SourceAuthorityEvaluationSession()
    try:
        with _bounded_native_git_io(preparation_deadline_monotonic_ns, monotonic_ns):
            with runner.bounded_git_io(preparation_deadline_monotonic_ns, monotonic_ns):
                source = _capture_source_identity(
                    _PM_BROKERAGE_ACCOUNT_SCOPE_PROFILE,
                    source_certification_run_id=source_certification_run_id,
                    authority_session=authority_session,
                    deadline_monotonic_ns=preparation_deadline_monotonic_ns,
                    monotonic_ns=monotonic_ns,
                )
                runtime_identity = current_source_authority._runtime_authority_identity(
                    Path(source.repository)
                )
    except Exception:
        authority_session.invalidate("account-scope cold authority proof failed")
        return PMAccountScopeColdPreparation(
            PMAccountScopePreparationStatus.SOURCE_AUTHORITY_BLOCKED,
            "SOURCE_AUTHORITY_BLOCKED",
            None,
        )
    if source.head != expected_source_head or source.tree != expected_source_tree:
        authority_session.invalidate("account-scope cold source mismatch")
        return PMAccountScopeColdPreparation(
            PMAccountScopePreparationStatus.SOURCE_AUTHORITY_BLOCKED,
            "REVIEWED_SOURCE_MISMATCH",
            None,
        )
    if not within_prep():
        authority_session.invalidate("account-scope cold preparation deadline")
        return PMAccountScopeColdPreparation(
            PMAccountScopePreparationStatus.SOURCE_AUTHORITY_BLOCKED,
            "PREPARATION_DEADLINE_EXCEEDED",
            None,
        )
    session = _AccountScopeAuthoritySession(
        attempt_id=attempt_id,
        expected_source_head=expected_source_head,
        expected_source_tree=expected_source_tree,
        source_certification_run_id=source_certification_run_id,
        selected_account_fingerprint=selected_account_fingerprint,
        source=source,
        authority_session=authority_session,
        runtime_authority_identity=runtime_identity,
    )
    return PMAccountScopeColdPreparation(
        PMAccountScopePreparationStatus.READY,
        "READY",
        session,
    )


def _revalidate_account_scope_authority_session(
    session: _AccountScopeAuthoritySession,
    *,
    deadline_monotonic_ns: int | None = None,
    monotonic_ns: Callable[[], int] | None = None,
) -> _SourceIdentity:
    return _revalidate_attempt_authority_session(
        session,
        expected_session_type=_AccountScopeAuthoritySession,
        profile=_PM_BROKERAGE_ACCOUNT_SCOPE_PROFILE,
        deadline_monotonic_ns=deadline_monotonic_ns,
        monotonic_ns=monotonic_ns,
    )


def prepare_pm_account_scope_attempt(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    source_certification_run_id: int,
    selected_account_fingerprint: str,
    deadline_monotonic_ns: int | None = None,
    monotonic_ns: Callable[[], int] | None = None,
    authority_session: _AccountScopeAuthoritySession | None = None,
) -> PMAccountScopeAttemptPreparation:
    """Consume one exact-source reservation in the account-scope namespace."""
    if type(attempt_id) is not str or _ATTEMPT_ID.fullmatch(attempt_id) is None:
        raise ValueError("account-scope attempt ID rejected")
    if (
        type(expected_source_head) is not str
        or _OBJECT_ID.fullmatch(expected_source_head) is None
        or type(expected_source_tree) is not str
        or _OBJECT_ID.fullmatch(expected_source_tree) is None
        or type(source_certification_run_id) is not int
        or source_certification_run_id <= 0
        or type(selected_account_fingerprint) is not str
        or _FINGERPRINT.fullmatch(selected_account_fingerprint) is None
        or (deadline_monotonic_ns is None) != (monotonic_ns is None)
        or (
            deadline_monotonic_ns is not None
            and (type(deadline_monotonic_ns) is not int or deadline_monotonic_ns <= 0)
        )
        or (monotonic_ns is not None and not callable(monotonic_ns))
    ):
        raise ValueError("account-scope attempt inputs rejected")

    def before_create() -> bool:
        if deadline_monotonic_ns is None or monotonic_ns is None:
            return True
        now = _native_monotonic_value(monotonic_ns)
        return now is not None and now < deadline_monotonic_ns

    if authority_session is not None:
        if (
            type(authority_session) is not _AccountScopeAuthoritySession
            or authority_session.attempt_id != attempt_id
            or authority_session.expected_source_head != expected_source_head
            or authority_session.expected_source_tree != expected_source_tree
            or authority_session.source_certification_run_id
            != source_certification_run_id
            or authority_session.selected_account_fingerprint
            != selected_account_fingerprint
            or authority_session.invalidated_reason is not None
        ):
            return PMAccountScopeAttemptPreparation(
                PMAccountScopePreparationStatus.SOURCE_AUTHORITY_BLOCKED,
                "SOURCE_AUTHORITY_BLOCKED",
                None,
            )
        authority_session.acceptance_deadline_monotonic_ns = deadline_monotonic_ns
        authority_session.monotonic_ns = monotonic_ns
        try:
            source = _revalidate_account_scope_authority_session(
                authority_session,
                deadline_monotonic_ns=deadline_monotonic_ns,
                monotonic_ns=monotonic_ns,
            )
        except Exception:
            return PMAccountScopeAttemptPreparation(
                PMAccountScopePreparationStatus.SOURCE_AUTHORITY_BLOCKED,
                "SOURCE_AUTHORITY_BLOCKED",
                None,
            )
    else:
        try:
            if deadline_monotonic_ns is not None and monotonic_ns is not None:
                with _bounded_native_git_io(deadline_monotonic_ns, monotonic_ns):
                    source = _capture_source_identity(
                        _PM_BROKERAGE_ACCOUNT_SCOPE_PROFILE,
                        source_certification_run_id=source_certification_run_id,
                        deadline_monotonic_ns=deadline_monotonic_ns,
                        monotonic_ns=monotonic_ns,
                    )
            else:
                source = _capture_source_identity(
                    _PM_BROKERAGE_ACCOUNT_SCOPE_PROFILE,
                    source_certification_run_id=source_certification_run_id,
                )
        except Exception:
            return PMAccountScopeAttemptPreparation(
                PMAccountScopePreparationStatus.SOURCE_AUTHORITY_BLOCKED,
                "SOURCE_AUTHORITY_BLOCKED",
                None,
            )
    if source.head != expected_source_head or source.tree != expected_source_tree:
        return PMAccountScopeAttemptPreparation(
            PMAccountScopePreparationStatus.SOURCE_AUTHORITY_BLOCKED,
            "REVIEWED_SOURCE_MISMATCH",
            None,
        )
    try:
        directory, record_digest = _reserve_profile_attempt(
            profile=_PM_BROKERAGE_ACCOUNT_SCOPE_PROFILE,
            attempt_id=attempt_id,
            source=source,
            expected_source_head=expected_source_head,
            expected_source_tree=expected_source_tree,
            selected_account_fingerprint=selected_account_fingerprint,
            pre_create_check=before_create,
        )
    except _AttemptReservationDeadlineExpired:
        return PMAccountScopeAttemptPreparation(
            PMAccountScopePreparationStatus.RESERVATION_FAILED,
            "SUPERVISOR_DEADLINE_BEFORE_RESERVATION",
            None,
        )
    except FileExistsError:
        return PMAccountScopeAttemptPreparation(
            PMAccountScopePreparationStatus.ATTEMPT_ALREADY_CONSUMED,
            "ATTEMPT_ALREADY_CONSUMED",
            None,
        )
    except Exception:
        try:
            (
                _resolve_attempt_root()
                / f"{_PM_BROKERAGE_ACCOUNT_SCOPE_PROFILE.attempt_prefix}{attempt_id}"
            ).lstat()
        except FileNotFoundError:
            status = PMAccountScopePreparationStatus.RESERVATION_FAILED
            reason = "ATTEMPT_RESERVATION_FAILED"
        except (OSError, ValueError):
            status = PMAccountScopePreparationStatus.ATTEMPT_ALREADY_CONSUMED
            reason = "ATTEMPT_RESERVATION_OUTCOME_UNKNOWN"
        else:
            status = PMAccountScopePreparationStatus.ATTEMPT_ALREADY_CONSUMED
            reason = "ATTEMPT_RESERVATION_OUTCOME_UNKNOWN"
        return PMAccountScopeAttemptPreparation(status, reason, None)
    reservation = PMAccountScopeAttemptReservation(
        attempt_id=attempt_id,
        expected_source_head=expected_source_head,
        expected_source_tree=expected_source_tree,
        selected_account_fingerprint=selected_account_fingerprint,
        source=source,
        attempt_directory=directory,
        attempt_record_sha256=record_digest,
        _authority_session=authority_session,
    )
    return PMAccountScopeAttemptPreparation(
        PMAccountScopePreparationStatus.READY,
        "READY",
        reservation,
    )


def prepare_pm2a_metadata_attempt(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    source_certification_run_id: int,
    deadline_monotonic_ns: int | None = None,
    monotonic_ns: Callable[[], int] | None = None,
    authority_session: _PM2AMetadataAuthoritySession | None = None,
) -> PM2AMetadataAttemptPreparation:
    """Admit and reserve one metadata-only attempt under its closed profile.

    The profile fixes the canonical portfolio-manager worktree, feature ref,
    origin, and metadata-specific custody namespace. It never accepts an
    account identifier or caller-supplied trust path. The required run ID
    selects one exact hosted FULL source proof; it does not search history.
    """
    if not isinstance(attempt_id, str) or _ATTEMPT_ID.fullmatch(attempt_id) is None:
        raise ValueError("attempt_id must be 32 lowercase hexadecimal characters")
    if (
        not isinstance(expected_source_head, str)
        or _OBJECT_ID.fullmatch(expected_source_head) is None
        or not isinstance(expected_source_tree, str)
        or _OBJECT_ID.fullmatch(expected_source_tree) is None
    ):
        raise ValueError("expected source HEAD and tree must be lowercase Git IDs")
    if type(source_certification_run_id) is not int or source_certification_run_id <= 0:
        raise ValueError("source_certification_run_id must be a positive integer")
    if (deadline_monotonic_ns is None) != (monotonic_ns is None) or (
        deadline_monotonic_ns is not None
        and (
            type(deadline_monotonic_ns) is not int
            or deadline_monotonic_ns <= 0
            or not callable(monotonic_ns)
        )
    ):
        raise ValueError("metadata reservation deadline rejected")

    def before_create() -> bool:
        if deadline_monotonic_ns is None or monotonic_ns is None:
            return True
        try:
            now = monotonic_ns()
        except Exception:
            return False
        return type(now) is int and 0 <= now < deadline_monotonic_ns

    if authority_session is not None:
        if (
            type(authority_session) is not _PM2AMetadataAuthoritySession
            or authority_session.attempt_id != attempt_id
            or authority_session.expected_source_head != expected_source_head
            or authority_session.expected_source_tree != expected_source_tree
            or authority_session.source_certification_run_id
            != source_certification_run_id
            or authority_session.invalidated_reason is not None
        ):
            return PM2AMetadataAttemptPreparation(
                PM2AMetadataPreparationStatus.SOURCE_AUTHORITY_BLOCKED,
                "SOURCE_AUTHORITY_BLOCKED",
                None,
            )
        if deadline_monotonic_ns is not None and monotonic_ns is not None:
            authority_session.acceptance_deadline_monotonic_ns = deadline_monotonic_ns
            authority_session.monotonic_ns = monotonic_ns
        try:
            source = _revalidate_pm2a_metadata_authority_session(
                authority_session,
                deadline_monotonic_ns=deadline_monotonic_ns,
                monotonic_ns=monotonic_ns,
            )
        except Exception:
            return PM2AMetadataAttemptPreparation(
                PM2AMetadataPreparationStatus.SOURCE_AUTHORITY_BLOCKED,
                "SOURCE_AUTHORITY_BLOCKED",
                None,
            )
    else:
        try:
            if deadline_monotonic_ns is not None and monotonic_ns is not None:
                with _bounded_native_git_io(deadline_monotonic_ns, monotonic_ns):
                    source = _capture_source_identity(
                        _PM2A_METADATA_PROFILE,
                        source_certification_run_id=source_certification_run_id,
                        deadline_monotonic_ns=deadline_monotonic_ns,
                        monotonic_ns=monotonic_ns,
                    )
            else:
                source = _capture_source_identity(
                    _PM2A_METADATA_PROFILE,
                    source_certification_run_id=source_certification_run_id,
                )
        except Exception:
            return PM2AMetadataAttemptPreparation(
                PM2AMetadataPreparationStatus.SOURCE_AUTHORITY_BLOCKED,
                "SOURCE_AUTHORITY_BLOCKED",
                None,
            )
    if source.head != expected_source_head or source.tree != expected_source_tree:
        return PM2AMetadataAttemptPreparation(
            PM2AMetadataPreparationStatus.SOURCE_AUTHORITY_BLOCKED,
            "REVIEWED_SOURCE_MISMATCH",
            None,
        )
    try:
        directory, record_digest = _reserve_profile_attempt(
            profile=_PM2A_METADATA_PROFILE,
            attempt_id=attempt_id,
            source=source,
            expected_source_head=expected_source_head,
            expected_source_tree=expected_source_tree,
            pre_create_check=before_create,
        )
    except _AttemptReservationDeadlineExpired:
        return PM2AMetadataAttemptPreparation(
            PM2AMetadataPreparationStatus.RESERVATION_FAILED,
            "SUPERVISOR_DEADLINE_BEFORE_RESERVATION",
            None,
        )
    except FileExistsError:
        return PM2AMetadataAttemptPreparation(
            PM2AMetadataPreparationStatus.ATTEMPT_ALREADY_CONSUMED,
            "ATTEMPT_ALREADY_CONSUMED",
            None,
        )
    except Exception:
        try:
            reservation_path = _resolve_attempt_root() / (
                f"{_PM2A_METADATA_PROFILE.attempt_prefix}{attempt_id}"
            )
            reservation_path.lstat()
        except FileNotFoundError:
            reservation_status = PM2AMetadataPreparationStatus.RESERVATION_FAILED
            reservation_reason = "ATTEMPT_RESERVATION_FAILED"
        except (OSError, ValueError):
            reservation_status = PM2AMetadataPreparationStatus.ATTEMPT_ALREADY_CONSUMED
            reservation_reason = "ATTEMPT_RESERVATION_OUTCOME_UNKNOWN"
        else:
            # mkdir is the create-once consumption point. A later write/fsync
            # failure must not make this attempt ID appear reusable.
            reservation_status = PM2AMetadataPreparationStatus.ATTEMPT_ALREADY_CONSUMED
            reservation_reason = "ATTEMPT_RESERVATION_OUTCOME_UNKNOWN"
        return PM2AMetadataAttemptPreparation(
            reservation_status,
            reservation_reason,
            None,
        )
    reservation = PM2AMetadataAttemptReservation(
        attempt_id,
        expected_source_head,
        expected_source_tree,
        source,
        directory,
        record_digest,
        _authority_session=authority_session,
    )
    return PM2AMetadataAttemptPreparation(
        PM2AMetadataPreparationStatus.READY, "READY", reservation
    )


def pm2a_metadata_source_is_current(
    reservation: PM2AMetadataAttemptReservation,
    *,
    deadline_monotonic_ns: int | None = None,
    monotonic_ns: Callable[[], int] | None = None,
) -> bool:
    """Recheck the exact metadata profile source without accepting new paths."""
    session = (
        reservation._authority_session
        if isinstance(reservation, PM2AMetadataAttemptReservation)
        else None
    )
    ambient = _NATIVE_GIT_IO_DEADLINE.get()
    eff_deadline = (
        deadline_monotonic_ns
        if deadline_monotonic_ns is not None
        else (
            session.acceptance_deadline_monotonic_ns
            if type(session) is _PM2AMetadataAuthoritySession
            and session.acceptance_deadline_monotonic_ns is not None
            else (ambient[0] if ambient is not None else None)
        )
    )
    eff_clock = (
        monotonic_ns
        if monotonic_ns is not None
        else (
            session.monotonic_ns
            if type(session) is _PM2AMetadataAuthoritySession
            and session.monotonic_ns is not None
            else (ambient[1] if ambient is not None else None)
        )
    )
    if not _valid_metadata_reservation(
        reservation,
        deadline_monotonic_ns=eff_deadline,
        monotonic_ns=eff_clock,
    ):
        return False
    if session is not None:
        if (
            type(session) is not _PM2AMetadataAuthoritySession
            or session.attempt_id != reservation.attempt_id
            or session.expected_source_head != reservation.expected_source_head
            or session.expected_source_tree != reservation.expected_source_tree
            or session.source_certification_run_id
            != reservation.source.source_certification_run_id
        ):
            if hasattr(session, "invalidate"):
                session.invalidate("reservation session identity mismatch")
            return False
        try:
            current = _revalidate_pm2a_metadata_authority_session(
                session,
                deadline_monotonic_ns=eff_deadline,
                monotonic_ns=eff_clock,
            )
        except Exception:
            return False
        return (
            current == reservation.source
            and current.head == reservation.expected_source_head
            and current.tree == reservation.expected_source_tree
        )
    try:
        if eff_deadline is not None and eff_clock is not None:
            with _bounded_native_git_io(eff_deadline, eff_clock):
                current = _capture_source_identity(
                    _PM2A_METADATA_PROFILE,
                    source_certification_run_id=reservation.source.source_certification_run_id,
                    deadline_monotonic_ns=eff_deadline,
                    monotonic_ns=eff_clock,
                )
        else:
            current = _capture_source_identity(
                _PM2A_METADATA_PROFILE,
                source_certification_run_id=reservation.source.source_certification_run_id,
            )
    except Exception:
        return False
    return (
        current == reservation.source
        and current.head == reservation.expected_source_head
        and current.tree == reservation.expected_source_tree
    )


def pm_account_scope_source_is_current(
    reservation: PMAccountScopeAttemptReservation,
    *,
    deadline_monotonic_ns: int | None = None,
    monotonic_ns: Callable[[], int] | None = None,
) -> bool:
    """Recheck account-scope attempt identity under its own profile contract."""
    session = (
        reservation._authority_session
        if type(reservation) is PMAccountScopeAttemptReservation
        else None
    )
    ambient = _NATIVE_GIT_IO_DEADLINE.get()
    eff_deadline = (
        deadline_monotonic_ns
        if deadline_monotonic_ns is not None
        else (
            session.acceptance_deadline_monotonic_ns
            if type(session) is _AccountScopeAuthoritySession
            and session.acceptance_deadline_monotonic_ns is not None
            else (ambient[0] if ambient is not None else None)
        )
    )
    eff_clock = (
        monotonic_ns
        if monotonic_ns is not None
        else (
            session.monotonic_ns
            if type(session) is _AccountScopeAuthoritySession
            and session.monotonic_ns is not None
            else (ambient[1] if ambient is not None else None)
        )
    )
    if not _valid_account_scope_reservation(
        reservation,
        deadline_monotonic_ns=eff_deadline,
        monotonic_ns=eff_clock,
    ):
        return False
    if session is not None:
        if (
            type(session) is not _AccountScopeAuthoritySession
            or session.attempt_id != reservation.attempt_id
            or session.expected_source_head != reservation.expected_source_head
            or session.expected_source_tree != reservation.expected_source_tree
            or session.source_certification_run_id
            != reservation.source.source_certification_run_id
            or session.selected_account_fingerprint
            != reservation.selected_account_fingerprint
        ):
            session.invalidate("account-scope reservation session mismatch")
            return False
        try:
            current = _revalidate_account_scope_authority_session(
                session,
                deadline_monotonic_ns=eff_deadline,
                monotonic_ns=eff_clock,
            )
        except Exception:
            return False
        return (
            current == reservation.source
            and current.head == reservation.expected_source_head
            and current.tree == reservation.expected_source_tree
        )
    try:
        if eff_deadline is not None and eff_clock is not None:
            with _bounded_native_git_io(eff_deadline, eff_clock):
                current = _capture_source_identity(
                    _PM_BROKERAGE_ACCOUNT_SCOPE_PROFILE,
                    source_certification_run_id=reservation.source.source_certification_run_id,
                    deadline_monotonic_ns=eff_deadline,
                    monotonic_ns=eff_clock,
                )
        else:
            current = _capture_source_identity(
                _PM_BROKERAGE_ACCOUNT_SCOPE_PROFILE,
                source_certification_run_id=reservation.source.source_certification_run_id,
            )
    except Exception:
        return False
    return (
        current == reservation.source
        and current.head == reservation.expected_source_head
        and current.tree == reservation.expected_source_tree
    )


def prepare_pm_operational_native_synthetic_cold_source(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    source_certification_run_id: int,
    preparation_deadline_monotonic_ns: int,
    monotonic_ns: Callable[[], int],
) -> PMOperationalNativeSyntheticColdPreparation:
    """Read-only cold source proof bounded separately from 60s native acceptance."""
    if not isinstance(attempt_id, str) or _ATTEMPT_ID.fullmatch(attempt_id) is None:
        raise ValueError("attempt_id must be 32 lowercase hexadecimal characters")
    if (
        not isinstance(expected_source_head, str)
        or _OBJECT_ID.fullmatch(expected_source_head) is None
        or not isinstance(expected_source_tree, str)
        or _OBJECT_ID.fullmatch(expected_source_tree) is None
        or type(source_certification_run_id) is not int
        or source_certification_run_id <= 0
        or type(preparation_deadline_monotonic_ns) is not int
        or preparation_deadline_monotonic_ns <= 0
        or not callable(monotonic_ns)
    ):
        raise ValueError("synthetic native cold preparation inputs rejected")

    def within_prep() -> bool:
        now = _native_monotonic_value(monotonic_ns)
        return now is not None and now < preparation_deadline_monotonic_ns

    if not within_prep():
        return PMOperationalNativeSyntheticColdPreparation(
            PMOperationalNativeSyntheticPreparationStatus.SOURCE_AUTHORITY_BLOCKED,
            "PREPARATION_DEADLINE_EXCEEDED",
            None,
        )

    from scripts import checkpoint_runner as runner
    from scripts import current_source_authority

    authority_session = current_source_authority.SourceAuthorityEvaluationSession()
    try:
        with _bounded_native_git_io(preparation_deadline_monotonic_ns, monotonic_ns):
            with runner.bounded_git_io(preparation_deadline_monotonic_ns, monotonic_ns):
                source = _capture_source_identity(
                    _OPERATIONAL_NATIVE_SYNTHETIC_PROFILE,
                    source_certification_run_id=source_certification_run_id,
                    authority_session=authority_session,
                    deadline_monotonic_ns=preparation_deadline_monotonic_ns,
                    monotonic_ns=monotonic_ns,
                )
                runtime_identity = current_source_authority._runtime_authority_identity(
                    Path(source.repository)
                )
    except Exception:
        authority_session.invalidate("cold source authority preparation failed")
        return PMOperationalNativeSyntheticColdPreparation(
            PMOperationalNativeSyntheticPreparationStatus.SOURCE_AUTHORITY_BLOCKED,
            "SOURCE_AUTHORITY_BLOCKED",
            None,
        )
    if source.head != expected_source_head or source.tree != expected_source_tree:
        authority_session.invalidate("cold source head/tree mismatch")
        return PMOperationalNativeSyntheticColdPreparation(
            PMOperationalNativeSyntheticPreparationStatus.SOURCE_AUTHORITY_BLOCKED,
            "REVIEWED_SOURCE_MISMATCH",
            None,
        )
    if not within_prep():
        authority_session.invalidate("cold preparation deadline exceeded")
        return PMOperationalNativeSyntheticColdPreparation(
            PMOperationalNativeSyntheticPreparationStatus.SOURCE_AUTHORITY_BLOCKED,
            "PREPARATION_DEADLINE_EXCEEDED",
            None,
        )
    session = _SyntheticNativeAuthoritySession(
        attempt_id=attempt_id,
        expected_source_head=expected_source_head,
        expected_source_tree=expected_source_tree,
        source_certification_run_id=source_certification_run_id,
        source=source,
        authority_session=authority_session,
        runtime_authority_identity=runtime_identity,
    )
    return PMOperationalNativeSyntheticColdPreparation(
        PMOperationalNativeSyntheticPreparationStatus.READY,
        "READY",
        session,
    )


def _revalidate_synthetic_native_authority_session(
    session: _SyntheticNativeAuthoritySession,
    *,
    deadline_monotonic_ns: int | None = None,
    monotonic_ns: Callable[[], int] | None = None,
) -> _SourceIdentity:
    return _revalidate_attempt_authority_session(
        session,
        expected_session_type=_SyntheticNativeAuthoritySession,
        profile=_OPERATIONAL_NATIVE_SYNTHETIC_PROFILE,
        deadline_monotonic_ns=deadline_monotonic_ns,
        monotonic_ns=monotonic_ns,
    )


def _revalidate_attempt_authority_session(
    session: _SyntheticNativeAuthoritySession | _PM2AMetadataAuthoritySession,
    *,
    expected_session_type: type[
        _SyntheticNativeAuthoritySession | _PM2AMetadataAuthoritySession
    ],
    profile: _AttemptProfile,
    deadline_monotonic_ns: int | None = None,
    monotonic_ns: Callable[[], int] | None = None,
) -> _SourceIdentity:
    """Revalidate all mutable authority inputs for an attempt-scoped session."""
    if type(session) is not expected_session_type:
        raise _SourceChanged
    if session.invalidated_reason is not None:
        raise _SourceChanged
    effective_deadline = (
        deadline_monotonic_ns
        if deadline_monotonic_ns is not None
        else session.acceptance_deadline_monotonic_ns
    )
    effective_clock = monotonic_ns if monotonic_ns is not None else session.monotonic_ns
    if (effective_deadline is None) != (effective_clock is None):
        session.invalidate("acceptance deadline binding is incomplete")
        raise _SourceChanged
    if effective_deadline is not None and effective_clock is not None:
        now = _native_monotonic_value(effective_clock)
        if now is None or now >= effective_deadline:
            session.invalidate("acceptance deadline expired")
            raise _SourceChanged
    expected = session.source
    refresh_authority_session = None
    native_git_token = None
    if effective_deadline is not None and effective_clock is not None:
        native_git_token = _NATIVE_GIT_IO_DEADLINE.set(
            (effective_deadline, effective_clock)
        )
    try:
        if (
            expected.source_certification_run_id != session.source_certification_run_id
            or expected.head != session.expected_source_head
            or expected.tree != session.expected_source_tree
            or not _valid_retained_source_proof(
                expected,
                deadline_monotonic_ns=effective_deadline,
                monotonic_ns=effective_clock,
            )
        ):
            raise _SourceChanged
        root = Path(_git_text(_REPO_ROOT, "rev-parse", "--show-toplevel")).resolve(
            strict=True
        )
        branch = _git_text(_REPO_ROOT, "branch", "--show-current")
        head = _git_text(_REPO_ROOT, "rev-parse", "--verify", "HEAD").lower()
        tree = _git_text(_REPO_ROOT, "show", "-s", "--format=%T", "HEAD").lower()
        porcelain = _git_text(
            _REPO_ROOT, "status", "--porcelain=v1", "--untracked-files=all"
        )
        origin = _git_text(_REPO_ROOT, "remote", "get-url", "origin")
        if (
            root != profile.expected_worktree
            or str(root) != expected.repository
            or branch != profile.expected_branch
            or branch != expected.branch
            or origin != _EXPECTED_ORIGIN
            or origin != expected.origin
            or porcelain
            or head != expected.head
            or tree != expected.tree
        ):
            raise _SourceChanged
        remote = _git_text(
            _REPO_ROOT,
            "ls-remote",
            "--refs",
            "origin",
            profile.feature_ref,
            _DEVELOP_REF,
        )
        refs: dict[str, str] = {}
        for line in remote.splitlines():
            parts = line.split("\t")
            if len(parts) != 2 or parts[1] in refs:
                raise _SourceChanged
            refs[parts[1]] = parts[0].lower()
        feature_head = refs.get(profile.feature_ref)
        develop_head = refs.get(_DEVELOP_REF)
        if (
            set(refs) != {profile.feature_ref, _DEVELOP_REF}
            or feature_head != head
            or feature_head != expected.remote_feature_head
            or develop_head != expected.remote_develop_head
            or _git_status(
                _REPO_ROOT, "merge-base", "--is-ancestor", develop_head, head
            )
            != 0
        ):
            raise _SourceChanged

        from scripts import checkpoint_runner as runner
        from scripts import current_source_authority
        from scripts import develop_reuse_successor as reuse

        proof_record = json.loads(expected.retained_source_proof_json or "null")
        if (
            type(proof_record) is not dict
            or proof_record.get("schema")
            not in {
                "arch152-pm-par7-retained-source-proof/v1",
                "arch152-pm-par7-retained-source-proof/v2",
            }
            or type(proof_record.get("active_coverage_evidence")) is not dict
        ):
            raise _SourceChanged

        def bounded_lookup(endpoint: str) -> object:
            timeout_seconds = 30.0
            if effective_deadline is not None:
                if effective_clock is None:
                    raise _SourceChanged
                now = _native_monotonic_value(effective_clock)
                if now is None or now >= effective_deadline:
                    raise _SourceChanged
                timeout_seconds = min(
                    timeout_seconds,
                    (effective_deadline - now) / 1_000_000_000,
                )
            value = runner._github_ci_source_static_lookup(
                endpoint, timeout_seconds=timeout_seconds
            )
            if effective_deadline is not None:
                now = _native_monotonic_value(effective_clock)
                if now is None or now >= effective_deadline:
                    raise _SourceChanged
            return value

        def bounded_authority_call(call: Callable[[], object]) -> object:
            if effective_deadline is None:
                return call()
            if effective_clock is None:
                raise _SourceChanged
            with runner.bounded_git_io(effective_deadline, effective_clock):
                value = call()
            now = _native_monotonic_value(effective_clock)
            if now is None or now >= effective_deadline:
                raise _SourceChanged
            return value

        reuse.refresh_retained_feature_full_metadata(
            bounded_lookup,
            repository=proof_record["repository"],
            repository_id=proof_record["repository_id"],
            branch=proof_record["branch"],
            head=proof_record["certified_head"],
            tree=proof_record["certified_tree"],
            run_id=expected.source_certification_run_id,
            evidence=proof_record["active_coverage_evidence"],
        )

        if Path(current_source_authority.__file__).resolve().parents[1] != root:
            raise _SourceChanged
        runtime_identity = bounded_authority_call(
            lambda: current_source_authority._runtime_authority_identity(root)
        )
        if runtime_identity != session.runtime_authority_identity:
            raise _SourceChanged

        specs = runner._checkpoint_specs()
        required_feature_checkpoints = (
            runner.ARCH152_PM1_NAME,
            runner.ARCH152_PM2D_B1_NAME,
            runner.ARCH152_PM_PAR2_NAME,
        )
        feature = bounded_authority_call(
            lambda: current_source_authority.evaluate_source_authority(
                root,
                publication_context=current_source_authority.PublicationContext.FEATURE,
                checkpoints=tuple(specs[name] for name in required_feature_checkpoints),
                session=session.authority_session,
            )
        )
        prospective = bounded_authority_call(
            lambda: current_source_authority.evaluate_source_authority(
                root,
                publication_context=current_source_authority.PublicationContext.PROSPECTIVE_DEVELOP,
                session=session.authority_session,
            )
        )
        if (
            not feature.passed
            or not prospective.passed
            or feature.head != head
            or feature.tree != tree
            or prospective.head != head
            or prospective.tree != tree
        ):
            raise _SourceChanged

        refs_after = _git_text(
            root,
            "ls-remote",
            "--refs",
            "origin",
            profile.feature_ref,
            _DEVELOP_REF,
        )
        if refs_after != remote:
            raise _SourceChanged
        final_state = _git_text(
            root, "status", "--porcelain=v1", "--untracked-files=all"
        )
        if (
            _git_text(root, "rev-parse", "--verify", "HEAD").lower() != head
            or _git_text(root, "show", "-s", "--format=%T", "HEAD").lower() != tree
            or final_state
            or _git_text(root, "remote", "get-url", "origin") != origin
        ):
            raise _SourceChanged
        if effective_deadline is not None and effective_clock is not None:
            now = _native_monotonic_value(effective_clock)
            if now is None or now >= effective_deadline:
                raise _SourceChanged
    except Exception:
        if refresh_authority_session is not None:
            refresh_authority_session.invalidate(
                "mutable source authority refresh failed"
            )
        session.invalidate("mutable source authority drift detected")
        raise _SourceChanged from None
    finally:
        if native_git_token is not None:
            _NATIVE_GIT_IO_DEADLINE.reset(native_git_token)
    return expected


def prepare_pm_operational_native_synthetic_attempt(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    source_certification_run_id: int,
    deadline_monotonic_ns: int,
    monotonic_ns: Callable[[], int],
    authority_session: _SyntheticNativeAuthoritySession | None = None,
) -> PMOperationalNativeSyntheticPreparation:
    """Reserve a separate synthetic-only native attempt after exact source proof."""
    if not isinstance(attempt_id, str) or _ATTEMPT_ID.fullmatch(attempt_id) is None:
        raise ValueError("attempt_id must be 32 lowercase hexadecimal characters")
    if (
        not isinstance(expected_source_head, str)
        or _OBJECT_ID.fullmatch(expected_source_head) is None
        or not isinstance(expected_source_tree, str)
        or _OBJECT_ID.fullmatch(expected_source_tree) is None
        or type(source_certification_run_id) is not int
        or source_certification_run_id <= 0
        or type(deadline_monotonic_ns) is not int
        or deadline_monotonic_ns <= 0
        or not callable(monotonic_ns)
    ):
        raise ValueError("synthetic native source or deadline identity rejected")

    def before_create() -> bool:
        try:
            now = monotonic_ns()
        except Exception:
            return False
        return type(now) is int and 0 <= now < deadline_monotonic_ns

    if authority_session is not None:
        if (
            type(authority_session) is not _SyntheticNativeAuthoritySession
            or authority_session.attempt_id != attempt_id
            or authority_session.expected_source_head != expected_source_head
            or authority_session.expected_source_tree != expected_source_tree
            or authority_session.source_certification_run_id
            != source_certification_run_id
        ):
            if type(authority_session) is _SyntheticNativeAuthoritySession:
                authority_session.invalidate("attempt identity mismatch")
            return PMOperationalNativeSyntheticPreparation(
                PMOperationalNativeSyntheticPreparationStatus.SOURCE_AUTHORITY_BLOCKED,
                "SOURCE_AUTHORITY_BLOCKED",
                None,
            )
        try:
            source = _revalidate_synthetic_native_authority_session(
                authority_session,
                deadline_monotonic_ns=deadline_monotonic_ns,
                monotonic_ns=monotonic_ns,
            )
        except Exception:
            return PMOperationalNativeSyntheticPreparation(
                PMOperationalNativeSyntheticPreparationStatus.SOURCE_AUTHORITY_BLOCKED,
                "SOURCE_AUTHORITY_BLOCKED",
                None,
            )
        authority_session.acceptance_deadline_monotonic_ns = deadline_monotonic_ns
        authority_session.monotonic_ns = monotonic_ns
    else:
        try:
            source = _capture_source_identity(
                _OPERATIONAL_NATIVE_SYNTHETIC_PROFILE,
                source_certification_run_id=source_certification_run_id,
                deadline_monotonic_ns=deadline_monotonic_ns,
                monotonic_ns=monotonic_ns,
            )
        except Exception:
            return PMOperationalNativeSyntheticPreparation(
                PMOperationalNativeSyntheticPreparationStatus.SOURCE_AUTHORITY_BLOCKED,
                "SOURCE_AUTHORITY_BLOCKED",
                None,
            )
    if source.head != expected_source_head or source.tree != expected_source_tree:
        if authority_session is not None:
            authority_session.invalidate("reviewed source mismatch")
        return PMOperationalNativeSyntheticPreparation(
            PMOperationalNativeSyntheticPreparationStatus.SOURCE_AUTHORITY_BLOCKED,
            "REVIEWED_SOURCE_MISMATCH",
            None,
        )
    try:
        directory, record_digest = _reserve_profile_attempt(
            profile=_OPERATIONAL_NATIVE_SYNTHETIC_PROFILE,
            attempt_id=attempt_id,
            source=source,
            expected_source_head=expected_source_head,
            expected_source_tree=expected_source_tree,
            pre_create_check=before_create,
        )
    except _AttemptReservationDeadlineExpired:
        return PMOperationalNativeSyntheticPreparation(
            PMOperationalNativeSyntheticPreparationStatus.RESERVATION_FAILED,
            "SUPERVISOR_DEADLINE_BEFORE_RESERVATION",
            None,
        )
    except FileExistsError:
        return PMOperationalNativeSyntheticPreparation(
            PMOperationalNativeSyntheticPreparationStatus.ATTEMPT_ALREADY_CONSUMED,
            "ATTEMPT_ALREADY_CONSUMED",
            None,
        )
    except Exception:
        return PMOperationalNativeSyntheticPreparation(
            PMOperationalNativeSyntheticPreparationStatus.ATTEMPT_ALREADY_CONSUMED,
            "ATTEMPT_RESERVATION_OUTCOME_UNKNOWN",
            None,
        )
    reservation = PMOperationalNativeSyntheticReservation(
        attempt_id,
        expected_source_head,
        expected_source_tree,
        source,
        directory,
        record_digest,
        _authority_session=authority_session,
    )
    return PMOperationalNativeSyntheticPreparation(
        PMOperationalNativeSyntheticPreparationStatus.READY,
        "READY",
        reservation,
    )


def pm_operational_native_synthetic_source_is_current(
    reservation: PMOperationalNativeSyntheticReservation,
) -> bool:
    if not _valid_operational_native_synthetic_reservation(reservation):
        return False
    session = reservation._authority_session
    if session is not None:
        if (
            session.attempt_id != reservation.attempt_id
            or session.expected_source_head != reservation.expected_source_head
            or session.expected_source_tree != reservation.expected_source_tree
            or session.source_certification_run_id
            != reservation.source.source_certification_run_id
        ):
            session.invalidate("reservation session identity mismatch")
            return False
        try:
            current = _revalidate_synthetic_native_authority_session(session)
        except Exception:
            return False
        return (
            current == reservation.source
            and current.head == reservation.expected_source_head
            and current.tree == reservation.expected_source_tree
        )
    try:
        current = _capture_source_identity(
            _OPERATIONAL_NATIVE_SYNTHETIC_PROFILE,
            source_certification_run_id=reservation.source.source_certification_run_id,
        )
    except Exception:
        return False
    return (
        current == reservation.source
        and current.head == reservation.expected_source_head
        and current.tree == reservation.expected_source_tree
    )


def create_pm_operational_native_synthetic_worker_claim(
    reservation: PMOperationalNativeSyntheticReservation,
    *,
    runtime_fingerprint: str,
    environment_sha256: str,
    entry_sha256: str,
    executable_sha256: str,
    deadline_monotonic_ns: int,
) -> tuple[Path, str] | None:
    """Durably consume the worker claim before the suspended process is released."""
    if (
        not _valid_operational_native_synthetic_reservation(reservation)
        or not pm_operational_native_synthetic_source_is_current(reservation)
        or any(
            type(value) is not str or _SHA256.fullmatch(value) is None
            for value in (
                runtime_fingerprint,
                environment_sha256,
                entry_sha256,
                executable_sha256,
            )
        )
        or type(deadline_monotonic_ns) is not int
        or deadline_monotonic_ns <= 0
    ):
        return None
    material = {
        "schema": "arch152-pm-operational-native-synthetic-worker-claim/v1",
        "attempt_id": reservation.attempt_id,
        "expected_source_head": reservation.expected_source_head,
        "expected_source_tree": reservation.expected_source_tree,
        "source_certification_run_id": reservation.source.source_certification_run_id,
        "attempt_record_sha256": reservation.attempt_record_sha256,
        "runtime_fingerprint": runtime_fingerprint,
        "environment_sha256": environment_sha256,
        "entry_sha256": entry_sha256,
        "executable_sha256": executable_sha256,
        "deadline_monotonic_ns": deadline_monotonic_ns,
        "loopback_address": "127.0.0.1",
        "loopback_port": 18765,
        "consumption": "CONSUMED_ON_CLAIM",
    }
    try:
        return _write_once(
            reservation.attempt_directory / "worker-claim.json", material
        )
    except Exception:
        return None


def validate_pm_operational_native_synthetic_worker_claim(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    source_certification_run_id: int,
    attempt_record_sha256: str,
    worker_claim_sha256: str,
    runtime_fingerprint: str,
    environment_sha256: str,
    entry_sha256: str,
    executable_sha256: str,
    deadline_monotonic_ns: int,
) -> bool:
    """Worker-side disk-only claim validation; deliberately does not run Git."""
    if (
        type(attempt_id) is not str
        or _ATTEMPT_ID.fullmatch(attempt_id) is None
        or type(expected_source_head) is not str
        or _OBJECT_ID.fullmatch(expected_source_head) is None
        or type(expected_source_tree) is not str
        or _OBJECT_ID.fullmatch(expected_source_tree) is None
        or type(source_certification_run_id) is not int
        or source_certification_run_id <= 0
        or type(deadline_monotonic_ns) is not int
        or deadline_monotonic_ns <= 0
        or any(
            type(value) is not str or _SHA256.fullmatch(value) is None
            for value in (
                attempt_record_sha256,
                worker_claim_sha256,
                runtime_fingerprint,
                environment_sha256,
                entry_sha256,
                executable_sha256,
            )
        )
    ):
        return False
    try:
        directory = _resolve_attempt_root() / (
            f"{_OPERATIONAL_NATIVE_SYNTHETIC_PROFILE.attempt_prefix}{attempt_id}"
        )
        directory_info = directory.lstat()
        expected_directory = _resolve_attempt_root() / (
            f"{_OPERATIONAL_NATIVE_SYNTHETIC_PROFILE.attempt_prefix}{attempt_id}"
        )
        if (
            not stat.S_ISDIR(directory_info.st_mode)
            or _is_reparse_point(directory_info)
            or directory.resolve(strict=True) != expected_directory.resolve(strict=True)
        ):
            return False
        record = _read_small_regular_file(directory / "attempt.json")
        if (
            record is None
            or hashlib.sha256(record).hexdigest() != attempt_record_sha256
        ):
            return False
        record_material = json.loads(record.decode("ascii"))
        if (
            type(record_material) is not dict
            or record_material.get("schema")
            != _OPERATIONAL_NATIVE_SYNTHETIC_PROFILE.reservation_schema
            or record_material.get("attempt_id") != attempt_id
            or record_material.get("expected_source_head") != expected_source_head
            or record_material.get("expected_source_tree") != expected_source_tree
            or record_material.get("consumption") != "CONSUMED_ON_RESERVATION"
        ):
            return False
        claim = _read_small_regular_file(directory / "worker-claim.json")
        if claim is None or hashlib.sha256(claim).hexdigest() != worker_claim_sha256:
            return False
        claim_material = json.loads(claim.decode("ascii"))
        return claim_material == {
            "schema": "arch152-pm-operational-native-synthetic-worker-claim/v1",
            "attempt_id": attempt_id,
            "expected_source_head": expected_source_head,
            "expected_source_tree": expected_source_tree,
            "source_certification_run_id": source_certification_run_id,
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
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return False


def persist_pm_operational_native_synthetic_outcome(
    reservation: PMOperationalNativeSyntheticReservation,
    evidence: Mapping[str, object],
    *,
    deadline_monotonic_ns: int,
    monotonic_ns: Callable[[], int],
) -> PMOperationalNativeSyntheticResult:
    """Write evidence and receipt once; accept only contemporaneous timely returns."""
    if not callable(monotonic_ns) or type(deadline_monotonic_ns) is not int:
        raise TypeError("synthetic native receipt deadline rejected")
    if not _valid_operational_native_synthetic_reservation(reservation):
        return PMOperationalNativeSyntheticResult(
            PMOperationalNativeSyntheticResultStatus.SOURCE_AUTHORITY_BLOCKED,
            "RESERVATION_INVALID",
            None,
            None,
            None,
            None,
            None,
        )
    if not _valid_synthetic_native_evidence(reservation, evidence):
        evidence_status = "AMBIGUOUS"
        evidence_reason = "EVIDENCE_SCHEMA_REJECTED"
        evidence_material = _minimal_synthetic_native_evidence(
            reservation,
            status=evidence_status,
            reason=evidence_reason,
        )
    else:
        evidence_status = str(evidence["status"])
        evidence_reason = str(evidence["reason"])
        evidence_material = dict(evidence)
    persist_started = _native_monotonic_value(monotonic_ns)
    now = persist_started
    if now is None:
        evidence_status = "AMBIGUOUS"
        evidence_reason = "SUPERVISOR_CLOCK_UNAVAILABLE"
        evidence_material = _minimal_synthetic_native_evidence(
            reservation,
            status=evidence_status,
            reason=evidence_reason,
        )
    try:
        evidence_path, evidence_digest = _write_once(
            reservation.attempt_directory / "evidence.json", evidence_material
        )
    except Exception:
        return PMOperationalNativeSyntheticResult(
            PMOperationalNativeSyntheticResultStatus.CONSUMED_AMBIGUOUS,
            "EVIDENCE_WRITE_UNRESOLVED",
            None,
            None,
            None,
            None,
            None,
        )
    after_evidence = _native_monotonic_value(monotonic_ns)
    timely_evidence = (
        after_evidence is not None and after_evidence < deadline_monotonic_ns
    )
    accepted_clean = (
        evidence_status == "CLEAN"
        and evidence_reason == "SYNTHETIC_NATIVE_CONTAINMENT_QUALIFIED"
        and timely_evidence
        and _valid_synthetic_native_clean_evidence(evidence_material)
    )
    receipt_status = (
        "CLEAN_ACCEPTED"
        if accepted_clean
        else "CONSUMED_AMBIGUOUS"
        if evidence_status == "AMBIGUOUS" or not timely_evidence
        else "CONSUMED_BLOCKED"
    )
    receipt_material = {
        "schema": "arch152-pm-operational-native-synthetic-completion-receipt/v1",
        "attempt_id": reservation.attempt_id,
        "attempt_record_sha256": reservation.attempt_record_sha256,
        "evidence_sha256": evidence_digest,
        "status": receipt_status,
        "parent_acceptance": "NOT_ASSERTED_ON_DISK",
        "accepted_before_deadline": False,
    }
    try:
        receipt_path, receipt_digest = _write_once(
            reservation.attempt_directory / "completion-receipt.json",
            receipt_material,
        )
    except Exception:
        return PMOperationalNativeSyntheticResult(
            PMOperationalNativeSyntheticResultStatus.CONSUMED_AMBIGUOUS,
            "COMPLETION_RECEIPT_WRITE_UNRESOLVED",
            evidence_path,
            evidence_digest,
            None,
            None,
            None,
        )
    accepted_at = _native_monotonic_value(monotonic_ns)
    persistence_ms = (
        round(max(0, accepted_at - persist_started) / 1_000_000, 3)
        if persist_started is not None and accepted_at is not None
        else None
    )
    if (
        accepted_clean
        and accepted_at is not None
        and accepted_at < deadline_monotonic_ns
    ):
        acceptance = PMOperationalNativeSyntheticAcceptance(
            reservation.attempt_id,
            evidence_digest,
            receipt_digest,
            accepted_at,
            _SYNTHETIC_ACCEPTANCE_ISSUER,
        )
        return PMOperationalNativeSyntheticResult(
            PMOperationalNativeSyntheticResultStatus.CLEAN_ACCEPTED,
            "SYNTHETIC_NATIVE_CONTAINMENT_QUALIFIED",
            evidence_path,
            evidence_digest,
            receipt_path,
            receipt_digest,
            acceptance,
            persistence_ms=persistence_ms,
        )
    deadline_exceeded = (
        not timely_evidence
        or accepted_at is None
        or accepted_at >= deadline_monotonic_ns
    )
    status = (
        PMOperationalNativeSyntheticResultStatus.CONSUMED_AMBIGUOUS
        if deadline_exceeded or evidence_status == "AMBIGUOUS"
        else PMOperationalNativeSyntheticResultStatus.CONSUMED_BLOCKED
    )
    return PMOperationalNativeSyntheticResult(
        status,
        "SUPERVISOR_DEADLINE_EXCEEDED" if deadline_exceeded else evidence_reason,
        evidence_path,
        evidence_digest,
        receipt_path,
        receipt_digest,
        None,
        persistence_ms=persistence_ms,
    )


def has_verified_pm_operational_native_synthetic_acceptance(
    reservation: PMOperationalNativeSyntheticReservation,
    acceptance: PMOperationalNativeSyntheticAcceptance | None,
) -> bool:
    """Verify a live acceptance token; reading receipt files cannot create one."""
    if (
        type(acceptance) is not PMOperationalNativeSyntheticAcceptance
        or acceptance._issuer is not _SYNTHETIC_ACCEPTANCE_ISSUER
        or acceptance.attempt_id != reservation.attempt_id
        or not _valid_operational_native_synthetic_reservation(reservation)
    ):
        return False
    evidence = _read_small_regular_file(reservation.attempt_directory / "evidence.json")
    receipt = _read_small_regular_file(
        reservation.attempt_directory / "completion-receipt.json"
    )
    return (
        evidence is not None
        and receipt is not None
        and hashlib.sha256(evidence).hexdigest() == acceptance.evidence_sha256
        and hashlib.sha256(receipt).hexdigest() == acceptance.receipt_sha256
        and acceptance.accepted_monotonic_ns >= 0
    )


def _minimal_synthetic_native_evidence(
    reservation: PMOperationalNativeSyntheticReservation,
    *,
    status: str,
    reason: str,
) -> dict[str, object]:
    return {
        "schema": "arch152-pm-operational-native-synthetic-evidence/v1",
        "qualification": "SYNTHETIC_NATIVE_CONTAINMENT_ONLY",
        "attempt_id": reservation.attempt_id,
        "expected_source_head": reservation.expected_source_head,
        "expected_source_tree": reservation.expected_source_tree,
        "source_certification_run_id": reservation.source.source_certification_run_id,
        "attempt_record_sha256": reservation.attempt_record_sha256,
        "status": status,
        "reason": reason,
    }


def _valid_synthetic_native_evidence(
    reservation: PMOperationalNativeSyntheticReservation,
    evidence: Mapping[str, object],
) -> bool:
    if type(evidence) is not dict or evidence.get("schema") != (
        "arch152-pm-operational-native-synthetic-evidence/v1"
    ):
        return False
    expected = {
        "schema",
        "qualification",
        "attempt_id",
        "expected_source_head",
        "expected_source_tree",
        "source_certification_run_id",
        "attempt_record_sha256",
        "status",
        "reason",
        "runtime",
        "containment",
        "effects",
        "completed_before_deadline",
        "total_deadline_seconds",
        "observed_at_utc",
    }
    optional = {
        "worker_failure_reason",
        "stage_timings_ms",
        "process_exit_origin",
        "failure_diagnostics",
    }
    keys = set(evidence)
    if not (expected <= keys <= (expected | optional)):
        return False
    if "worker_failure_reason" in evidence:
        wfr = evidence["worker_failure_reason"]
        if wfr is not None and (
            type(wfr) is not str or _SAFE_REASON.fullmatch(wfr) is None
        ):
            return False
    if "process_exit_origin" in evidence:
        origin = evidence["process_exit_origin"]
        if origin not in {
            "NATURAL_WORKER_EXIT",
            "PARENT_CLEANUP_TERMINATION",
            "EXIT_NOT_OBSERVED",
        }:
            return False
    if "failure_diagnostics" in evidence:
        diag = evidence["failure_diagnostics"]
        if diag is not None:
            if (
                type(diag) is not dict
                or set(diag) != {"stage", "operation", "win32_error", "wait_result"}
                or type(diag["stage"]) is not str
                or _SAFE_REASON.fullmatch(diag["stage"]) is None
                or type(diag["operation"]) is not str
                or not diag["operation"]
                or len(diag["operation"]) > 64
                or not all(ch.isalnum() or ch in {"_", "-"} for ch in diag["operation"])
                or (
                    diag["win32_error"] is not None
                    and (
                        type(diag["win32_error"]) is not int or diag["win32_error"] < 0
                    )
                )
                or (
                    diag["wait_result"] is not None
                    and (
                        type(diag["wait_result"]) is not int or diag["wait_result"] < 0
                    )
                )
            ):
                return False
    if "stage_timings_ms" in evidence:
        timings = evidence["stage_timings_ms"]
        if type(timings) is not dict or not all(
            type(k) is str
            and bool(k)
            and len(k) <= 64
            and not isinstance(v, bool)
            and isinstance(v, (int, float))
            and math.isfinite(v)
            and v >= 0
            for k, v in timings.items()
        ):
            return False
    return (
        evidence.get("qualification") == "SYNTHETIC_NATIVE_CONTAINMENT_ONLY"
        and evidence.get("attempt_id") == reservation.attempt_id
        and evidence.get("expected_source_head") == reservation.expected_source_head
        and evidence.get("expected_source_tree") == reservation.expected_source_tree
        and evidence.get("source_certification_run_id")
        == reservation.source.source_certification_run_id
        and evidence.get("attempt_record_sha256") == reservation.attempt_record_sha256
        and evidence.get("status") in {"CLEAN", "AMBIGUOUS", "BLOCKED"}
        and type(evidence.get("reason")) is str
        and _SAFE_REASON.fullmatch(evidence["reason"]) is not None
        and type(evidence.get("runtime")) is dict
        and type(evidence.get("containment")) is dict
        and type(evidence.get("effects")) is dict
        and type(evidence.get("completed_before_deadline")) is bool
        and evidence.get("total_deadline_seconds") == 60
        and type(evidence.get("observed_at_utc")) is str
    )


def _valid_synthetic_native_clean_evidence(evidence: Mapping[str, object]) -> bool:
    runtime = evidence.get("runtime")
    containment = evidence.get("containment")
    effects = evidence.get("effects")
    if (
        type(runtime) is not dict
        or type(containment) is not dict
        or type(effects) is not dict
    ):
        return False
    runtime_keys = {
        "direct_executable",
        "launcher_executable",
        "executable_sha256",
        "python_version",
        "source_root",
        "trusted_import_roots",
        "runtime_fingerprint",
        "environment_sha256",
        "entry_sha256",
    }
    runtime_hashes = (
        "executable_sha256",
        "runtime_fingerprint",
        "environment_sha256",
        "entry_sha256",
    )
    containment_values = {
        "job_configured": True,
        "process_created_suspended": True,
        "assigned_before_resume": True,
        "request_delivered_before_resume": True,
        "inherited_handle_count": 2,
        "resume_attempts": 1,
        "resume_previous_count": 1,
        "worker_claim_verified": True,
        "listener_active_witnessed": True,
        "listener_pid_matches_worker": True,
        "listener_address": "127.0.0.1",
        "listener_port": 18765,
        "listener_state": 2,
        "loopback_peer_verified": True,
        "reply_binding_valid": True,
        "process_exit_witnessed": True,
        "process_exit_code": 0,
        "process_exit_before_deadline": True,
        "loopback_closed_after_exit": True,
        "worker_handles_closed": True,
        "job_handle_closed": True,
        "pending_io_resolved": True,
    }
    containment_keys = {*containment_values, "listener_pid"}
    effect_names = {
        "oauth_attempts",
        "credential_reads",
        "credential_writes",
        "browser_launches",
        "provider_requests",
        "external_network_attempts",
        "broker_orders",
        "order_reviews",
        "cancellations",
    }
    return (
        evidence.get("status") == "CLEAN"
        and evidence.get("reason") == "SYNTHETIC_NATIVE_CONTAINMENT_QUALIFIED"
        and evidence.get("completed_before_deadline") is True
        and evidence.get("worker_failure_reason") is None
        and evidence.get("failure_diagnostics") is None
        and evidence.get("process_exit_origin") in {None, "NATURAL_WORKER_EXIT"}
        and set(runtime) == runtime_keys
        and all(
            type(runtime.get(name)) is str and _SHA256.fullmatch(runtime[name])
            for name in runtime_hashes
        )
        and type(runtime.get("direct_executable")) is str
        and type(runtime.get("launcher_executable")) is str
        and type(runtime.get("source_root")) is str
        and type(runtime.get("trusted_import_roots")) is list
        and bool(runtime["trusted_import_roots"])
        and set(containment) == containment_keys
        and all(
            containment.get(name) == value for name, value in containment_values.items()
        )
        and type(containment.get("listener_pid")) is int
        and containment["listener_pid"] > 0
        and set(effects) == effect_names
        and all(
            type(effects[name]) is int and effects[name] == 0 for name in effect_names
        )
    )


def _native_monotonic_value(monotonic_ns: Callable[[], int]) -> int | None:
    try:
        value = monotonic_ns()
    except Exception:
        return None
    return value if type(value) is int and value >= 0 else None


def claim_pm2a_metadata_worker_attempt(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    source_certification_run_id: int,
    attempt_record_sha256: str,
) -> tuple[PM2AMetadataAttemptReservation, str] | None:
    """Claim after a fresh live source reproof (standalone/legacy use)."""
    return _claim_pm2a_metadata_worker_attempt(
        attempt_id=attempt_id,
        expected_source_head=expected_source_head,
        expected_source_tree=expected_source_tree,
        source_certification_run_id=source_certification_run_id,
        attempt_record_sha256=attempt_record_sha256,
        reprove_source=True,
    )


def _claim_pm2a_metadata_worker_attempt_from_parent_witness(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    source_certification_run_id: int,
    attempt_record_sha256: str,
) -> tuple[PM2AMetadataAttemptReservation, str] | None:
    """Disk-only one-shot claim behind the parent's suspended-process witness."""
    return _claim_pm2a_metadata_worker_attempt(
        attempt_id=attempt_id,
        expected_source_head=expected_source_head,
        expected_source_tree=expected_source_tree,
        source_certification_run_id=source_certification_run_id,
        attempt_record_sha256=attempt_record_sha256,
        reprove_source=False,
    )


def _claim_pm2a_metadata_worker_attempt(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    source_certification_run_id: int,
    attempt_record_sha256: str,
    reprove_source: bool,
) -> tuple[PM2AMetadataAttemptReservation, str] | None:
    """Validate the canonical consumed record, optionally with live source proof."""
    if (
        not isinstance(attempt_id, str)
        or _ATTEMPT_ID.fullmatch(attempt_id) is None
        or not isinstance(expected_source_head, str)
        or _OBJECT_ID.fullmatch(expected_source_head) is None
        or not isinstance(expected_source_tree, str)
        or _OBJECT_ID.fullmatch(expected_source_tree) is None
        or type(source_certification_run_id) is not int
        or source_certification_run_id <= 0
        or not isinstance(attempt_record_sha256, str)
        or _SHA256.fullmatch(attempt_record_sha256) is None
    ):
        return None
    try:
        directory = _resolve_attempt_root() / (
            f"{_PM2A_METADATA_PROFILE.attempt_prefix}{attempt_id}"
        )
        record = directory / "attempt.json"
        record_info = record.lstat()
        if (
            not stat.S_ISREG(record_info.st_mode)
            or _is_reparse_point(record_info)
            or record_info.st_size > _MAX_METADATA_RESERVATION_BYTES
        ):
            return None
        with record.open("rb") as stream:
            opened_info = os.fstat(stream.fileno())
            if (
                opened_info.st_dev != record_info.st_dev
                or opened_info.st_ino != record_info.st_ino
                or _is_reparse_point(opened_info)
            ):
                return None
            raw = stream.read(_MAX_METADATA_RESERVATION_BYTES + 1)
        if (
            len(raw) > _MAX_METADATA_RESERVATION_BYTES
            or hashlib.sha256(raw).hexdigest() != attempt_record_sha256
        ):
            return None
        material = json.loads(raw.decode("ascii"))
        if (
            type(material) is not dict
            or set(material)
            != {
                "schema",
                "attempt_id",
                "expected_source_head",
                "expected_source_tree",
                "consumption",
                "source",
                "reserved_at_utc",
            }
            or material.get("schema") != _PM2A_METADATA_PROFILE.reservation_schema
            or material.get("attempt_id") != attempt_id
            or material.get("expected_source_head") != expected_source_head
            or material.get("expected_source_tree") != expected_source_tree
            or material.get("consumption") != "CONSUMED_ON_RESERVATION"
            or type(material.get("reserved_at_utc")) is not str
        ):
            return None
        source_record = material.get("source")
        if type(source_record) is not dict or set(source_record) != {
            "repository",
            "branch",
            "head",
            "tree",
            "origin",
            "remote_feature_head",
            "remote_develop_head",
            "feature_authority",
            "prospective_develop_authority",
            "source_certification_run_id",
            "retained_source_proof_json",
        }:
            return None
        source = _SourceIdentity(
            repository=source_record["repository"],
            branch=source_record["branch"],
            head=source_record["head"],
            tree=source_record["tree"],
            origin=source_record["origin"],
            remote_feature_head=source_record["remote_feature_head"],
            remote_develop_head=source_record["remote_develop_head"],
            feature_authority=source_record["feature_authority"],
            prospective_develop_authority=source_record[
                "prospective_develop_authority"
            ],
            source_certification_run_id=source_record["source_certification_run_id"],
            retained_source_proof_json=source_record["retained_source_proof_json"],
        )
        reservation = PM2AMetadataAttemptReservation(
            attempt_id,
            expected_source_head,
            expected_source_tree,
            source,
            directory,
            attempt_record_sha256,
        )
        if (
            source.source_certification_run_id != source_certification_run_id
            or not _valid_metadata_reservation(
                reservation, verify_source_proof=reprove_source
            )
            or (reprove_source and not pm2a_metadata_source_is_current(reservation))
        ):
            return None
        evidence_path = directory / "evidence.json"
        try:
            evidence_path.lstat()
        except FileNotFoundError:
            pass
        else:
            return None
        claim_material = {
            "schema": "arch152-pm2a-metadata-worker-claim/v1",
            "attempt_id": attempt_id,
            "expected_source_head": expected_source_head,
            "expected_source_tree": expected_source_tree,
            "source_certification_run_id": source_certification_run_id,
            "attempt_record_sha256": attempt_record_sha256,
            "consumption": "CONSUMED_ON_RESERVATION",
        }
        _, claim_digest = _write_once(directory / "worker-claim.json", claim_material)
        return reservation, claim_digest
    except (OSError, TypeError, ValueError, KeyError):
        return None


def claim_pm_account_scope_worker_attempt(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    source_certification_run_id: int,
    selected_account_fingerprint: str,
    attempt_record_sha256: str,
) -> tuple[PMAccountScopeAttemptReservation, str] | None:
    """Standalone account-scope claim with current-source reproof."""
    return _claim_pm_account_scope_worker_attempt(
        attempt_id=attempt_id,
        expected_source_head=expected_source_head,
        expected_source_tree=expected_source_tree,
        source_certification_run_id=source_certification_run_id,
        selected_account_fingerprint=selected_account_fingerprint,
        attempt_record_sha256=attempt_record_sha256,
        reprove_source=True,
    )


def _claim_pm_account_scope_worker_attempt_from_parent_witness(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    source_certification_run_id: int,
    selected_account_fingerprint: str,
    attempt_record_sha256: str,
) -> tuple[PMAccountScopeAttemptReservation, str] | None:
    """Disk-only account-scope claim after parent source/native verification."""
    return _claim_pm_account_scope_worker_attempt(
        attempt_id=attempt_id,
        expected_source_head=expected_source_head,
        expected_source_tree=expected_source_tree,
        source_certification_run_id=source_certification_run_id,
        selected_account_fingerprint=selected_account_fingerprint,
        attempt_record_sha256=attempt_record_sha256,
        reprove_source=False,
    )


def _claim_pm_account_scope_worker_attempt(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    source_certification_run_id: int,
    selected_account_fingerprint: str,
    attempt_record_sha256: str,
    reprove_source: bool,
) -> tuple[PMAccountScopeAttemptReservation, str] | None:
    if (
        type(attempt_id) is not str
        or _ATTEMPT_ID.fullmatch(attempt_id) is None
        or type(expected_source_head) is not str
        or _OBJECT_ID.fullmatch(expected_source_head) is None
        or type(expected_source_tree) is not str
        or _OBJECT_ID.fullmatch(expected_source_tree) is None
        or type(source_certification_run_id) is not int
        or source_certification_run_id <= 0
        or type(selected_account_fingerprint) is not str
        or _FINGERPRINT.fullmatch(selected_account_fingerprint) is None
        or type(attempt_record_sha256) is not str
        or _SHA256.fullmatch(attempt_record_sha256) is None
    ):
        return None
    try:
        directory = _resolve_attempt_root() / (
            f"{_PM_BROKERAGE_ACCOUNT_SCOPE_PROFILE.attempt_prefix}{attempt_id}"
        )
        raw = _read_small_regular_file(
            directory / "attempt.json",
            maximum_bytes=_MAX_METADATA_RESERVATION_BYTES,
        )
        if raw is None or hashlib.sha256(raw).hexdigest() != attempt_record_sha256:
            return None
        material = json.loads(
            raw.decode("ascii"), object_pairs_hook=_unique_json_object
        )
        required = {
            "schema",
            "attempt_id",
            "expected_source_head",
            "expected_source_tree",
            "consumption",
            "source",
            "reserved_at_utc",
            "selected_account_fingerprint",
            "account_scope_authority",
        }
        if (
            type(material) is not dict
            or set(material) != required
            or material.get("schema")
            != _PM_BROKERAGE_ACCOUNT_SCOPE_PROFILE.reservation_schema
            or material.get("attempt_id") != attempt_id
            or material.get("expected_source_head") != expected_source_head
            or material.get("expected_source_tree") != expected_source_tree
            or material.get("consumption") != "CONSUMED_ON_RESERVATION"
            or type(material.get("reserved_at_utc")) is not str
            or material.get("selected_account_fingerprint")
            != selected_account_fingerprint
            or material.get("account_scope_authority")
            != _account_scope_authority_material()
        ):
            return None
        source_record = material.get("source")
        if type(source_record) is not dict or set(source_record) != {
            "repository",
            "branch",
            "head",
            "tree",
            "origin",
            "remote_feature_head",
            "remote_develop_head",
            "feature_authority",
            "prospective_develop_authority",
            "source_certification_run_id",
            "retained_source_proof_json",
        }:
            return None
        source = _SourceIdentity(
            repository=source_record["repository"],
            branch=source_record["branch"],
            head=source_record["head"],
            tree=source_record["tree"],
            origin=source_record["origin"],
            remote_feature_head=source_record["remote_feature_head"],
            remote_develop_head=source_record["remote_develop_head"],
            feature_authority=source_record["feature_authority"],
            prospective_develop_authority=source_record[
                "prospective_develop_authority"
            ],
            source_certification_run_id=source_record["source_certification_run_id"],
            retained_source_proof_json=source_record["retained_source_proof_json"],
        )
        reservation = PMAccountScopeAttemptReservation(
            attempt_id=attempt_id,
            expected_source_head=expected_source_head,
            expected_source_tree=expected_source_tree,
            selected_account_fingerprint=selected_account_fingerprint,
            source=source,
            attempt_directory=directory,
            attempt_record_sha256=attempt_record_sha256,
        )
        if (
            source.source_certification_run_id != source_certification_run_id
            or not _valid_account_scope_reservation(
                reservation, verify_source_proof=reprove_source
            )
            or (reprove_source and not pm_account_scope_source_is_current(reservation))
        ):
            return None
        evidence_path = directory / "evidence.json"
        try:
            evidence_path.lstat()
        except FileNotFoundError:
            pass
        else:
            return None
        claim_material = {
            "schema": "arch152-pm-account-scope-worker-claim/v1",
            "attempt_id": attempt_id,
            "expected_source_head": expected_source_head,
            "expected_source_tree": expected_source_tree,
            "source_certification_run_id": source_certification_run_id,
            "selected_account_fingerprint": selected_account_fingerprint,
            "attempt_record_sha256": attempt_record_sha256,
            "consumption": "CONSUMED_ON_RESERVATION",
        }
        _, claim_digest = _write_once(directory / "worker-claim.json", claim_material)
        return reservation, claim_digest
    except (OSError, TypeError, ValueError, KeyError):
        return None


def pm_account_scope_worker_claim_sha256(
    reservation: PMAccountScopeAttemptReservation,
    *,
    deadline_monotonic_ns: int | None = None,
    monotonic_ns: Callable[[], int] | None = None,
) -> str | None:
    return _read_pm_account_scope_worker_claim_sha256(
        reservation,
        verify_source_proof=True,
        deadline_monotonic_ns=deadline_monotonic_ns,
        monotonic_ns=monotonic_ns,
    )


def _pm_account_scope_worker_claim_sha256_from_parent_witness(
    reservation: PMAccountScopeAttemptReservation,
) -> str | None:
    return _read_pm_account_scope_worker_claim_sha256(
        reservation, verify_source_proof=False
    )


def _read_pm_account_scope_worker_claim_sha256(
    reservation: PMAccountScopeAttemptReservation,
    *,
    verify_source_proof: bool,
    deadline_monotonic_ns: int | None = None,
    monotonic_ns: Callable[[], int] | None = None,
) -> str | None:
    if not _valid_account_scope_reservation(
        reservation,
        verify_source_proof=verify_source_proof,
        deadline_monotonic_ns=deadline_monotonic_ns,
        monotonic_ns=monotonic_ns,
    ):
        return None
    path = reservation.attempt_directory / "worker-claim.json"
    raw = _read_small_regular_file(path, maximum_bytes=_MAX_METADATA_RESERVATION_BYTES)
    if raw is None:
        return None
    expected = {
        "schema": "arch152-pm-account-scope-worker-claim/v1",
        "attempt_id": reservation.attempt_id,
        "expected_source_head": reservation.expected_source_head,
        "expected_source_tree": reservation.expected_source_tree,
        "source_certification_run_id": reservation.source.source_certification_run_id,
        "selected_account_fingerprint": reservation.selected_account_fingerprint,
        "attempt_record_sha256": reservation.attempt_record_sha256,
        "consumption": "CONSUMED_ON_RESERVATION",
    }
    expected_raw = (
        json.dumps(
            expected,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        + "\n"
    ).encode("ascii")
    if raw != expected_raw:
        return None
    return hashlib.sha256(raw).hexdigest()


def pm2a_metadata_worker_claim_sha256(
    reservation: PM2AMetadataAttemptReservation,
    *,
    deadline_monotonic_ns: int | None = None,
    monotonic_ns: Callable[[], int] | None = None,
) -> str | None:
    """Return the digest only for the exact durable claim bound to a reservation."""
    return _read_pm2a_metadata_worker_claim_sha256(
        reservation,
        verify_source_proof=True,
        deadline_monotonic_ns=deadline_monotonic_ns,
        monotonic_ns=monotonic_ns,
    )


def _pm2a_metadata_worker_claim_sha256_from_parent_witness(
    reservation: PM2AMetadataAttemptReservation,
) -> str | None:
    """Read a claim only after the suspended-process parent checked source freshness."""
    return _read_pm2a_metadata_worker_claim_sha256(
        reservation, verify_source_proof=False
    )


def _read_pm2a_metadata_worker_claim_sha256(
    reservation: PM2AMetadataAttemptReservation,
    *,
    verify_source_proof: bool,
    deadline_monotonic_ns: int | None = None,
    monotonic_ns: Callable[[], int] | None = None,
) -> str | None:
    if not _valid_metadata_reservation(
        reservation,
        verify_source_proof=verify_source_proof,
        deadline_monotonic_ns=deadline_monotonic_ns,
        monotonic_ns=monotonic_ns,
    ):
        return None
    path = reservation.attempt_directory / "worker-claim.json"
    try:
        path_info = path.lstat()
        if (
            not stat.S_ISREG(path_info.st_mode)
            or _is_reparse_point(path_info)
            or path_info.st_size > _MAX_METADATA_RESERVATION_BYTES
        ):
            return None
        with path.open("rb") as stream:
            opened_info = os.fstat(stream.fileno())
            if (
                opened_info.st_dev != path_info.st_dev
                or opened_info.st_ino != path_info.st_ino
                or _is_reparse_point(opened_info)
            ):
                return None
            raw = stream.read(_MAX_METADATA_RESERVATION_BYTES + 1)
        if len(raw) > _MAX_METADATA_RESERVATION_BYTES:
            return None
        material = json.loads(raw.decode("ascii"))
        expected = {
            "schema": "arch152-pm2a-metadata-worker-claim/v1",
            "attempt_id": reservation.attempt_id,
            "expected_source_head": reservation.expected_source_head,
            "expected_source_tree": reservation.expected_source_tree,
            "source_certification_run_id": (
                reservation.source.source_certification_run_id
            ),
            "attempt_record_sha256": reservation.attempt_record_sha256,
            "consumption": "CONSUMED_ON_RESERVATION",
        }
        expected_raw = (
            json.dumps(
                expected,
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
            + "\n"
        ).encode("ascii")
        if type(material) is not dict or material != expected or raw != expected_raw:
            return None
        return hashlib.sha256(raw).hexdigest()
    except (OSError, UnicodeDecodeError, ValueError, TypeError):
        return None


def write_pm2a_metadata_evidence(
    reservation: PM2AMetadataAttemptReservation,
    outcome: PM2AMetadataAttemptOutcome,
    *,
    deadline_monotonic_ns: int | None = None,
    monotonic_ns: Callable[[], int] | None = None,
) -> tuple[Path, str]:
    """Persist the fixed, allowlisted metadata outcome create-once."""
    if not _valid_metadata_reservation(
        reservation,
        deadline_monotonic_ns=deadline_monotonic_ns,
        monotonic_ns=monotonic_ns,
    ):
        raise ValueError("metadata reservation rejected")
    if (
        not isinstance(outcome, PM2AMetadataAttemptOutcome)
        or type(outcome.status) is not str
        or outcome.status not in _METADATA_OUTCOME_REASONS
        or type(outcome.reason) is not str
        or outcome.reason
        not in _METADATA_OUTCOME_REASONS.get(outcome.status, frozenset())
        or type(outcome.source_stable) is not bool
        or type(outcome.provider_attempts_complete) is not bool
        or (
            outcome.containment is not None
            and not _valid_metadata_containment(outcome.containment)
        )
        or (
            outcome.containment is not None
            and outcome.containment.process_exit
            in {
                PM2AMetadataProcessExitStatus.UNCONFIRMED,
                PM2AMetadataProcessExitStatus.EXITED_NONZERO,
            }
            and outcome.status != "AMBIGUOUS"
        )
        or (
            outcome.containment is not None
            and outcome.containment.process_exit_before_deadline is False
            and outcome.status != "AMBIGUOUS"
        )
        or (
            outcome.containment is not None
            and (
                outcome.containment.worker_creation
                is PM2AMetadataWorkerCreationStatus.UNKNOWN
                or outcome.containment.job_assignment
                is PM2AMetadataJobAssignmentStatus.UNKNOWN
                or outcome.containment.request_delivery
                is PM2AMetadataRequestDeliveryStatus.UNKNOWN
            )
            and outcome.status != "AMBIGUOUS"
        )
        or (
            outcome.containment is not None
            and outcome.containment.resume_attempts > 0
            and outcome.containment.loopback_cleanup
            not in {
                PM2AMetadataLoopbackCleanupStatus.VERIFIED_CLOSED,
                PM2AMetadataLoopbackCleanupStatus.NOT_REQUIRED,
            }
            and outcome.status != "AMBIGUOUS"
        )
        or (
            outcome.containment is not None
            and outcome.containment.parent_cleanup
            in {
                PM2AMetadataParentCleanupStatus.FAILED,
                PM2AMetadataParentCleanupStatus.UNRESOLVED,
            }
            and outcome.status != "AMBIGUOUS"
        )
        or (
            outcome.status == "CAPTURED_FOR_REVIEW"
            and outcome.containment is not None
            and (
                outcome.schema_qualification is None
                or outcome.schema_qualification.status
                is not SchemaQualificationStatus.COMPLETE
                or outcome.containment.worker_creation
                is not PM2AMetadataWorkerCreationStatus.SUSPENDED
                or outcome.containment.job_assignment
                is not PM2AMetadataJobAssignmentStatus.ASSIGNED
                or outcome.containment.request_delivery
                is not PM2AMetadataRequestDeliveryStatus.DELIVERED
                or outcome.containment.resume_attempts != 1
                or outcome.containment.process_exit
                is not PM2AMetadataProcessExitStatus.EXITED_ZERO
                or outcome.containment.process_exit_before_deadline is not True
                or outcome.containment.loopback_cleanup
                not in {
                    PM2AMetadataLoopbackCleanupStatus.VERIFIED_CLOSED,
                    PM2AMetadataLoopbackCleanupStatus.NOT_REQUIRED,
                }
                or outcome.containment.parent_cleanup
                is not PM2AMetadataParentCleanupStatus.COMPLETE
                or not outcome.provider_attempts_complete
            )
        )
        or any(
            type(value) is not int or value < 0
            for value in (
                outcome.oauth_factory_invocation_attempts,
                outcome.session_context_attempts,
                outcome.session_contexts_opened,
                outcome.tools_list_call_attempts,
                outcome.tools_list_pages_received,
            )
        )
        or type(outcome.total_deadline_seconds) not in {int, float}
        or type(outcome.per_request_deadline_seconds) not in {int, float}
        or not 0
        < outcome.total_deadline_seconds
        <= _MAX_METADATA_TOTAL_DEADLINE_SECONDS
        or not 0
        < outcome.per_request_deadline_seconds
        <= _MAX_METADATA_REQUEST_DEADLINE_SECONDS
        or outcome.per_request_deadline_seconds > outcome.total_deadline_seconds
        or outcome.oauth_factory_invocation_attempts > 1
        or outcome.session_context_attempts > 1
        or outcome.session_contexts_opened > 1
        or outcome.session_contexts_opened > outcome.session_context_attempts
        or outcome.oauth_factory_invocation_attempts > outcome.session_context_attempts
        or outcome.tools_list_call_attempts > 20
        or outcome.tools_list_pages_received > outcome.tools_list_call_attempts
        or (
            outcome.tools_list_call_attempts > 0
            and outcome.session_contexts_opened != 1
        )
        or (
            outcome.schema_qualification is not None
            and not isinstance(
                outcome.schema_qualification, CurrentReadSchemaQualification
            )
        )
        or (
            outcome.schema_qualification is not None
            and not _valid_metadata_schema_result(outcome.schema_qualification)
        )
        or type(outcome.tool_classifications) is not tuple
        or any(
            not isinstance(item, PM2AMetadataToolClassification)
            or type(item.tool_name) is not str
            or item.tool_name not in READ_TOOLS
            or type(item.input_schema_shape) is not str
            or item.input_schema_shape not in {"CLOSED", "INCOMPLETE", "UNKNOWN"}
            or type(item.output_schema_shape) is not str
            or item.output_schema_shape not in {"CLOSED", "INCOMPLETE", "UNKNOWN"}
            or type(item.account_argument_status) is not str
            or item.account_argument_status
            not in {field_status.value for field_status in SchemaFieldStatus}
            or type(item.account_echo_status) is not str
            or item.account_echo_status
            not in {"PRESENT", "ABSENT", "UNKNOWN", "NOT_REQUIRED"}
            or type(item.cursor_argument_status) is not str
            or item.cursor_argument_status
            not in {"PRESENT", "ABSENT", "UNKNOWN", "NOT_REQUIRED"}
            or type(item.cursor_response_status) is not str
            or item.cursor_response_status
            not in {"PRESENT", "ABSENT", "UNKNOWN", "NOT_REQUIRED"}
            for item in outcome.tool_classifications
        )
        or (
            outcome.schema_qualification is not None
            and len(outcome.tool_classifications)
            != len(outcome.schema_qualification.read_tools)
        )
        or (
            outcome.schema_qualification is not None
            and tuple(item.tool_name for item in outcome.tool_classifications)
            != tuple(item.name for item in outcome.schema_qualification.read_tools)
        )
        or (outcome.schema_qualification is None and outcome.tool_classifications)
    ):
        raise ValueError("metadata outcome rejected")
    schema_result = outcome.schema_qualification
    material: dict[str, object] = {
        "schema": "arch152-pm2a-metadata-observation/v1",
        "attempt_id": reservation.attempt_id,
        "expected_source_head": reservation.expected_source_head,
        "expected_source_tree": reservation.expected_source_tree,
        "source": _source_record(reservation.source, include_metadata_proof=True),
        "source_stable_after_attempt": outcome.source_stable,
        "attempt_record_sha256": reservation.attempt_record_sha256,
        "status": outcome.status,
        "reason": outcome.reason,
        "attempt_consumption": "CONSUMED_ON_RESERVATION",
        "automatic_retry": "FORBIDDEN",
        "deadlines_seconds": {
            "total": outcome.total_deadline_seconds,
            "per_request": outcome.per_request_deadline_seconds,
        },
        "provider_attempts": {
            "oauth_factory_invocation_attempts": (
                outcome.oauth_factory_invocation_attempts
            ),
            "session_context_attempts": outcome.session_context_attempts,
            "session_contexts_opened": outcome.session_contexts_opened,
            "tools_list_call_attempts": outcome.tools_list_call_attempts,
            "tools_list_pages_received": outcome.tools_list_pages_received,
            "count_basis": (
                "EXACT" if outcome.provider_attempts_complete else "LOWER_BOUND"
            ),
        },
        "dispatch_attempts": {
            "read_tool": 0,
            "account_read": 0,
            "order_read": 0,
            "review": 0,
            "placement": 0,
            "cancellation": 0,
            "other_tool": 0,
        },
        "provider_order_scope": "CURRENT_PROVIDER_ORDER_SCOPE_UNQUALIFIED",
        "schema_qualification": _metadata_schema_material(
            schema_result, outcome.tool_classifications
        ),
    }
    if outcome.containment is not None:
        material["worker_containment"] = _metadata_containment_material(
            outcome.containment
        )
    return _write_once(reservation.attempt_directory / "evidence.json", material)


def write_pm2a_metadata_completion_receipt(
    reservation: PM2AMetadataAttemptReservation,
    *,
    evidence_sha256: str,
    worker_claim_sha256: str | None,
    deadline_monotonic_ns: int | None = None,
    monotonic_ns: Callable[[], int] | None = None,
) -> tuple[Path, str]:
    """Persist source/evidence digests without asserting self-attested durability."""
    if (
        not _valid_metadata_reservation(
            reservation,
            deadline_monotonic_ns=deadline_monotonic_ns,
            monotonic_ns=monotonic_ns,
        )
        or not isinstance(evidence_sha256, str)
        or _SHA256.fullmatch(evidence_sha256) is None
        or (
            worker_claim_sha256 is not None
            and (
                not isinstance(worker_claim_sha256, str)
                or _SHA256.fullmatch(worker_claim_sha256) is None
            )
        )
    ):
        raise ValueError("metadata completion receipt rejected")
    material = {
        "schema": "arch152-pm2a-metadata-completion-receipt/v1",
        "attempt_id": reservation.attempt_id,
        "expected_source_head": reservation.expected_source_head,
        "expected_source_tree": reservation.expected_source_tree,
        "source_certification_run_id": (reservation.source.source_certification_run_id),
        "attempt_record_sha256": reservation.attempt_record_sha256,
        "worker_claim_sha256": worker_claim_sha256,
        "evidence_sha256": evidence_sha256,
        "qualification": "REQUIRES_CONTEMPORANEOUS_PARENT_ACCEPTANCE",
    }
    return _write_once(
        reservation.attempt_directory / "completion-receipt.json", material
    )


def write_pm_account_scope_evidence(
    reservation: PMAccountScopeAttemptReservation,
    outcome: PMAccountScopeAttemptOutcome,
    *,
    worker_claim_sha256: str | None,
    deadline_monotonic_ns: int | None = None,
    monotonic_ns: Callable[[], int] | None = None,
    allow_late_failure_evidence: bool = False,
) -> tuple[Path, str]:
    """Persist only fixed account-scope classifications and bounded counts."""
    if (
        type(allow_late_failure_evidence) is not bool
        or (
            allow_late_failure_evidence
            and (
                type(outcome) is not PMAccountScopeAttemptOutcome
                or outcome.status == "CAPTURED_FOR_REVIEW"
                or deadline_monotonic_ns is not None
                or monotonic_ns is not None
            )
        )
        or not _valid_account_scope_reservation(
            reservation,
            verify_source_proof=not allow_late_failure_evidence,
            deadline_monotonic_ns=deadline_monotonic_ns,
            monotonic_ns=monotonic_ns,
        )
        or type(outcome) is not PMAccountScopeAttemptOutcome
        or type(outcome.status) is not str
        or outcome.status not in _ACCOUNT_SCOPE_OUTCOME_REASONS
        or type(outcome.reason) is not str
        or outcome.reason not in _ACCOUNT_SCOPE_OUTCOME_REASONS[outcome.status]
        or type(outcome.source_stable) is not bool
        or type(outcome.schema_status) is not str
        or outcome.schema_status
        not in {"NOT_ATTEMPTED", "INCOMPLETE", "MALFORMED", "MISMATCH", "MATCHED"}
        or any(
            type(value) is not int or value < 0
            for value in (
                outcome.schema_pages,
                outcome.schema_tool_count,
                outcome.tools_list_call_attempts,
                outcome.account_call_attempts,
                outcome.account_responses,
                outcome.portfolio_call_attempts,
                outcome.portfolio_responses,
                outcome.position_call_attempts,
                outcome.position_responses,
                outcome.order_call_attempts,
                outcome.order_responses,
                outcome.quote_call_attempts,
                outcome.quote_responses,
                outcome.read_tool_call_count,
                outcome.read_tool_response_count,
                outcome.account_bound_call_count,
                outcome.account_count,
                outcome.eligible_account_count,
                outcome.position_pages,
                outcome.position_count,
                outcome.order_pages,
                outcome.order_count,
                outcome.quote_call_count,
            )
        )
        or outcome.schema_pages > 20
        or outcome.tools_list_call_attempts > 20
        or outcome.schema_pages > outcome.tools_list_call_attempts
        or outcome.schema_tool_count > len(READ_TOOLS)
        or outcome.read_tool_call_count > 58
        or outcome.account_call_attempts > 1
        or outcome.portfolio_call_attempts > 1
        or outcome.position_call_attempts > 3
        or outcome.order_call_attempts > 3
        or outcome.quote_call_attempts > 50
        or outcome.read_tool_response_count > outcome.read_tool_call_count
        or outcome.account_responses > outcome.account_call_attempts
        or outcome.portfolio_responses > outcome.portfolio_call_attempts
        or outcome.position_responses > outcome.position_call_attempts
        or outcome.order_responses > outcome.order_call_attempts
        or outcome.quote_responses > outcome.quote_call_attempts
        or outcome.read_tool_call_count
        != sum(
            (
                outcome.account_call_attempts,
                outcome.portfolio_call_attempts,
                outcome.position_call_attempts,
                outcome.order_call_attempts,
                outcome.quote_call_attempts,
            )
        )
        or outcome.read_tool_response_count
        != sum(
            (
                outcome.account_responses,
                outcome.portfolio_responses,
                outcome.position_responses,
                outcome.order_responses,
                outcome.quote_responses,
            )
        )
        or outcome.position_pages > outcome.position_responses
        or outcome.order_pages > outcome.order_responses
        or outcome.quote_call_count != outcome.quote_call_attempts
        or outcome.account_bound_call_count
        != outcome.portfolio_call_attempts
        + outcome.position_call_attempts
        + outcome.order_call_attempts
        or outcome.account_bound_call_count > outcome.read_tool_call_count
        or outcome.account_count > 100
        or outcome.eligible_account_count > outcome.account_count
        or outcome.position_pages > 3
        or outcome.position_count > 1000
        or outcome.order_pages > 3
        or outcome.order_count > 300
        or outcome.quote_call_count > 50
        or any(
            type(value) is not bool
            for value in (
                outcome.position_feed_complete,
                outcome.order_feed_complete,
                outcome.account_selection_bound,
                outcome.request_counts_exact,
                outcome.schema_counts_exact,
            )
        )
        or any(
            value is not None and type(value) is not bool
            for value in (
                outcome.portfolio_values_available,
                outcome.quotes_fresh,
                outcome.portfolio_echo_observed,
                outcome.position_echo_observed,
                outcome.order_echo_observed,
            )
        )
        or type(outcome.raw_response_correlation_status) is not str
        or outcome.raw_response_correlation_status
        not in {
            "VERIFIED_FOR_RECEIVED_RESPONSES",
            "NOT_ESTABLISHED",
            "REJECTED",
        }
        or (
            outcome.containment is not None
            and not _valid_metadata_containment(outcome.containment)
        )
        or not _valid_account_scope_transport_diagnostics(outcome.transport_diagnostics)
        or (
            outcome.status == "CAPTURED_FOR_REVIEW"
            and (
                not outcome.source_stable
                or outcome.schema_status != "MATCHED"
                or outcome.schema_pages < 1
                or outcome.schema_tool_count != len(READ_TOOLS)
                or outcome.read_tool_call_count != outcome.read_tool_response_count
                or outcome.tools_list_call_attempts != outcome.schema_pages
                or not outcome.schema_counts_exact
                or not outcome.account_selection_bound
                or outcome.raw_response_correlation_status
                != "VERIFIED_FOR_RECEIVED_RESPONSES"
                or outcome.account_call_attempts != 1
                or outcome.account_responses != 1
                or outcome.portfolio_call_attempts != 1
                or outcome.portfolio_responses != 1
                or outcome.position_call_attempts != outcome.position_responses
                or outcome.order_call_attempts != outcome.order_responses
                or outcome.quote_call_attempts != outcome.quote_responses
                or outcome.account_bound_call_count
                != outcome.portfolio_call_attempts
                + outcome.position_call_attempts
                + outcome.order_call_attempts
                or outcome.account_count < 1
                or outcome.eligible_account_count < 1
                or not outcome.position_feed_complete
                or not outcome.order_feed_complete
                or outcome.position_pages < 1
                or outcome.order_pages < 1
                or outcome.containment is None
                or outcome.containment.worker_creation
                is not PM2AMetadataWorkerCreationStatus.SUSPENDED
                or outcome.containment.job_assignment
                is not PM2AMetadataJobAssignmentStatus.ASSIGNED
                or outcome.containment.request_delivery
                is not PM2AMetadataRequestDeliveryStatus.DELIVERED
                or outcome.containment.resume_attempts != 1
                or outcome.containment.process_exit
                is not PM2AMetadataProcessExitStatus.EXITED_ZERO
                or outcome.containment.process_exit_before_deadline is not True
                or outcome.containment.loopback_cleanup
                is not PM2AMetadataLoopbackCleanupStatus.NOT_REQUIRED
                or outcome.containment.parent_cleanup
                is not PM2AMetadataParentCleanupStatus.COMPLETE
            )
        )
        or (
            worker_claim_sha256 is not None
            and (
                type(worker_claim_sha256) is not str
                or _SHA256.fullmatch(worker_claim_sha256) is None
            )
        )
    ):
        raise ValueError("account-scope outcome rejected")
    material: dict[str, object] = {
        "schema": _ACCOUNT_SCOPE_EVIDENCE_SCHEMA,
        "attempt_id": reservation.attempt_id,
        "expected_source_head": reservation.expected_source_head,
        "expected_source_tree": reservation.expected_source_tree,
        "source": _source_record(reservation.source, include_metadata_proof=True),
        "selected_account_fingerprint": reservation.selected_account_fingerprint,
        "attempt_record_sha256": reservation.attempt_record_sha256,
        "worker_claim_sha256": worker_claim_sha256,
        "status": outcome.status,
        "reason": outcome.reason,
        "source_stable_after_attempt": outcome.source_stable,
        "attempt_consumption": "CONSUMED_ON_RESERVATION",
        "automatic_retry": "FORBIDDEN",
        "schema_qualification": {
            "status": outcome.schema_status,
            "tools_list_pages": outcome.schema_pages,
            "tools_list_call_attempts": outcome.tools_list_call_attempts,
            "count_basis": (
                "EXACT_LOCAL_REQUEST_ATTEMPTS"
                if outcome.schema_counts_exact
                else "LOWER_BOUND_UNAVAILABLE_WORKER_REPLY"
            ),
            "recognized_read_tools": outcome.schema_tool_count,
            "pinned_baseline_schema_sha256_pairs": [
                {"tool_name": name, "input_sha256": pair[0], "output_sha256": pair[1]}
                for name, pair in _ACCOUNT_SCOPE_SCHEMA_FINGERPRINTS
            ],
            "order_scope": "SCHEMA_ONLY_UNPROVEN",
        },
        "wire_observation": {
            "wire_policy_version": _ACCOUNT_SCOPE_WIRE_POLICY_VERSION,
            "read_tool_calls": outcome.read_tool_call_count,
            "read_tool_responses": outcome.read_tool_response_count,
            "account_bound_calls": outcome.account_bound_call_count,
            "request_binding": (
                "SELECTED_FROM_EXACT_DISCOVERY_RESPONSE"
                if outcome.account_selection_bound
                else "NOT_ESTABLISHED"
            ),
            "response_correlation": outcome.raw_response_correlation_status,
            "response_format": _ACCOUNT_SCOPE_RESPONSE_FORMAT,
            "automatic_retry": "FORBIDDEN",
            "maximum_response_bytes": _ACCOUNT_SCOPE_MAX_RESPONSE_BYTES,
            "maximum_sse_events": _ACCOUNT_SCOPE_MAX_SSE_EVENTS,
            "maximum_sse_lines": _ACCOUNT_SCOPE_MAX_SSE_LINES,
            "maximum_sse_messages_per_response": _ACCOUNT_SCOPE_MAX_SSE_MESSAGES,
            "transport_diagnostics": outcome.transport_diagnostics.to_dict(),
        },
        "selected_account_scope": {
            "account_count": outcome.account_count,
            "eligible_account_count": outcome.eligible_account_count,
            "portfolio_values_available": outcome.portfolio_values_available,
            "portfolio_echo_observed": outcome.portfolio_echo_observed,
            "positions": {
                "pages": outcome.position_pages,
                "rows": outcome.position_count,
                "terminal_page_observed": outcome.position_feed_complete,
                "account_echo_observed": outcome.position_echo_observed,
            },
            "orders": {
                "pages": outcome.order_pages,
                "rows": outcome.order_count,
                "terminal_page_observed": outcome.order_feed_complete,
                "account_echo_observed": outcome.order_echo_observed,
                "provider_scope": "ALL_SOURCE_AND_AGE_COMPLETENESS_UNQUALIFIED",
                "retention_window": "UNKNOWN",
                "advanced_orders": "OUT_OF_SCOPE",
            },
            "quotes": {
                "calls": outcome.quote_call_count,
                "fresh": outcome.quotes_fresh,
                "scope": "VALIDATED_SELECTED_ACCOUNT_POSITIONS_ONLY",
            },
            "independent_account_corroboration": "NOT_PERFORMED",
            "account_exposure": "UNQUALIFIED",
            "adoptable": False,
        },
        "dispatch_attempts": {
            "count_basis": (
                "EXACT_LOCAL_REQUEST_ATTEMPTS"
                if outcome.request_counts_exact
                else "LOWER_BOUND_UNAVAILABLE_WORKER_REPLY"
            ),
            "provider_receipt_count_basis": "LOWER_BOUND",
            "responses_basis": "EXACT_RAW_HTTP_RESPONSE_BODIES_OBSERVED",
            "accounts": {
                "requests": outcome.account_call_attempts,
                "responses": outcome.account_responses,
            },
            "portfolio": {
                "requests": outcome.portfolio_call_attempts,
                "responses": outcome.portfolio_responses,
            },
            "positions": {
                "requests": outcome.position_call_attempts,
                "responses": outcome.position_responses,
            },
            "orders": {
                "requests": outcome.order_call_attempts,
                "responses": outcome.order_responses,
            },
            "quotes": {
                "requests": outcome.quote_call_attempts,
                "responses": outcome.quote_responses,
            },
            "review": 0,
            "placement": 0,
            "cancellation": 0,
            "other_tool": 0,
        },
    }
    if outcome.containment is not None:
        material["worker_containment"] = _metadata_containment_material(
            outcome.containment
        )
    return _write_once(reservation.attempt_directory / "evidence.json", material)


def write_pm_account_scope_completion_receipt(
    reservation: PMAccountScopeAttemptReservation,
    *,
    evidence_sha256: str,
    worker_claim_sha256: str,
    outcome: PMAccountScopeAttemptOutcome,
    source_verified_after_worker: bool,
    accepted_monotonic_ns: int,
    deadline_monotonic_ns: int,
    monotonic_ns: Callable[[], int],
) -> tuple[Path, str, PMAccountScopeCompletionReceipt]:
    """Create a receipt only after on-time exact-profile parent acceptance."""
    now = _native_monotonic_value(monotonic_ns)
    if (
        not _valid_account_scope_reservation(
            reservation,
            deadline_monotonic_ns=deadline_monotonic_ns,
            monotonic_ns=monotonic_ns,
        )
        or type(outcome) is not PMAccountScopeAttemptOutcome
        or outcome.status != "CAPTURED_FOR_REVIEW"
        or outcome.reason != "ACCOUNT_SCOPE_OBSERVATION_COMPLETE"
        or source_verified_after_worker is not True
        or type(accepted_monotonic_ns) is not int
        or type(deadline_monotonic_ns) is not int
        or now is None
        or accepted_monotonic_ns < 0
        or now is None
        or accepted_monotonic_ns > now
        or accepted_monotonic_ns >= deadline_monotonic_ns
        or not callable(monotonic_ns)
        or type(evidence_sha256) is not str
        or _SHA256.fullmatch(evidence_sha256) is None
        or type(worker_claim_sha256) is not str
        or _SHA256.fullmatch(worker_claim_sha256) is None
    ):
        raise ValueError("account-scope completion receipt rejected")
    evidence_raw = _read_small_regular_file(
        reservation.attempt_directory / "evidence.json", maximum_bytes=262_144
    )
    if (
        evidence_raw is None
        or hashlib.sha256(evidence_raw).hexdigest() != evidence_sha256
        or _pm_account_scope_worker_claim_sha256_from_parent_witness(reservation)
        != worker_claim_sha256
    ):
        raise ValueError("account-scope evidence or claim digest rejected")
    material = {
        "schema": _ACCOUNT_SCOPE_RECEIPT_SCHEMA,
        "attempt_id": reservation.attempt_id,
        "expected_source_head": reservation.expected_source_head,
        "expected_source_tree": reservation.expected_source_tree,
        "source_certification_run_id": reservation.source.source_certification_run_id,
        "selected_account_fingerprint": reservation.selected_account_fingerprint,
        "attempt_record_sha256": reservation.attempt_record_sha256,
        "worker_claim_sha256": worker_claim_sha256,
        "evidence_sha256": evidence_sha256,
        "source_verified_after_worker": True,
        "accepted_monotonic_ns": accepted_monotonic_ns,
        "deadline_monotonic_ns": deadline_monotonic_ns,
        "profile_outcome": "CAPTURED_FOR_REVIEW/ACCOUNT_SCOPE_OBSERVATION_COMPLETE",
        "qualification": "REQUIRES_INDEPENDENT_REVIEW",
        "adoptable": False,
    }
    path, digest = _write_once(
        reservation.attempt_directory / "completion-receipt.json", material
    )
    raw = _read_small_regular_file(path, maximum_bytes=16_384)
    if raw is None or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("account-scope receipt verification failed")
    if not pm_account_scope_source_is_current(
        reservation,
        deadline_monotonic_ns=deadline_monotonic_ns,
        monotonic_ns=monotonic_ns,
    ):
        raise ValueError("account-scope final source verification failed")
    source_verified_ns = _native_monotonic_value(monotonic_ns)
    if (
        source_verified_ns is None
        or accepted_monotonic_ns > source_verified_ns
        or source_verified_ns >= deadline_monotonic_ns
    ):
        raise ValueError("account-scope receipt completed after its deadline")
    receipt = PMAccountScopeCompletionReceipt(
        attempt_id=reservation.attempt_id,
        evidence_sha256=evidence_sha256,
        receipt_sha256=digest,
        accepted_monotonic_ns=accepted_monotonic_ns,
        source_verified_monotonic_ns=source_verified_ns,
        _issuer=_ACCOUNT_SCOPE_RECEIPT_ISSUER,
    )
    return path, digest, receipt


def _metadata_containment_material(
    facts: PM2AMetadataContainmentFacts,
) -> dict[str, object]:
    return {
        "worker_creation": facts.worker_creation.value,
        "job_assignment": facts.job_assignment.value,
        "request_delivery": facts.request_delivery.value,
        "resume_attempts": facts.resume_attempts,
        "process_exit": facts.process_exit.value,
        "process_exit_before_deadline": facts.process_exit_before_deadline,
        "loopback_cleanup": facts.loopback_cleanup.value,
        "parent_cleanup": facts.parent_cleanup.value,
        "worker_claim_sha256": facts.worker_claim_sha256,
        "browser_termination": facts.browser_termination,
        "supervisor_deadline_seconds": 60,
    }


def _metadata_schema_material(
    result: CurrentReadSchemaQualification | None,
    classifications: tuple[PM2AMetadataToolClassification, ...],
) -> dict[str, object] | None:
    if result is None:
        return None
    return {
        "status": result.status.value,
        "tools_list_pages": result.tools_list_pages,
        "pagination_complete": result.pagination_complete,
        "quarantined_tool_count": result.quarantined_tool_count,
        "order_scope": "SCHEMA_ONLY_UNPROVEN",
        "tool_schema_hashes": [
            {
                "tool_name": item.name,
                "input_schema_sha256": item.input_schema_sha256,
                "output_schema_sha256": item.output_schema_sha256,
            }
            for item in result.read_tools
        ],
        "tool_classifications": [asdict(item) for item in classifications],
    }


def _valid_metadata_schema_result(
    result: CurrentReadSchemaQualification,
) -> bool:
    if (
        not isinstance(result.status, SchemaQualificationStatus)
        or type(result.tools_list_pages) is not int
        or not 0 <= result.tools_list_pages <= 20
        or type(result.pagination_complete) is not bool
        or type(result.quarantined_tool_count) is not int
        or not 0 <= result.quarantined_tool_count <= 1_000_000
        or result.order_scope is not OrderScopeQualification.SCHEMA_ONLY_UNPROVEN
        or type(result.read_tools) is not tuple
        or len(result.read_tools) != len(READ_TOOLS)
    ):
        return False
    for expected_name, fact in zip(READ_TOOLS, result.read_tools, strict=True):
        if (
            not isinstance(fact, ReadToolSchemaFact)
            or type(fact.name) is not str
            or fact.name != expected_name
            or type(fact.advertised) is not bool
            or (
                fact.input_schema_sha256 is not None
                and (
                    not isinstance(fact.input_schema_sha256, str)
                    or _SHA256.fullmatch(fact.input_schema_sha256) is None
                )
            )
            or (
                fact.output_schema_sha256 is not None
                and (
                    not isinstance(fact.output_schema_sha256, str)
                    or _SHA256.fullmatch(fact.output_schema_sha256) is None
                )
            )
        ):
            return False
    return True


def _valid_metadata_containment(facts: PM2AMetadataContainmentFacts) -> bool:
    if (
        type(facts) is not PM2AMetadataContainmentFacts
        or type(facts.worker_creation) is not PM2AMetadataWorkerCreationStatus
        or type(facts.job_assignment) is not PM2AMetadataJobAssignmentStatus
        or type(facts.request_delivery) is not PM2AMetadataRequestDeliveryStatus
        or type(facts.resume_attempts) is not int
        or facts.resume_attempts not in {0, 1}
        or type(facts.process_exit) is not PM2AMetadataProcessExitStatus
        or type(facts.process_exit_before_deadline) not in {bool, type(None)}
        or type(facts.loopback_cleanup) is not PM2AMetadataLoopbackCleanupStatus
        or type(facts.parent_cleanup) is not PM2AMetadataParentCleanupStatus
        or (
            facts.worker_claim_sha256 is not None
            and (
                type(facts.worker_claim_sha256) is not str
                or _SHA256.fullmatch(facts.worker_claim_sha256) is None
            )
        )
        or facts.browser_termination != "NOT_CLAIMED"
    ):
        return False
    process_signaled = facts.process_exit in {
        PM2AMetadataProcessExitStatus.EXITED_ZERO,
        PM2AMetadataProcessExitStatus.EXITED_NONZERO,
    }
    if process_signaled != (facts.process_exit_before_deadline is not None):
        return False
    if facts.resume_attempts == 0:
        if facts.loopback_cleanup is not PM2AMetadataLoopbackCleanupStatus.NOT_STARTED:
            return False
    elif facts.loopback_cleanup is PM2AMetadataLoopbackCleanupStatus.NOT_STARTED:
        return False
    if facts.worker_creation in {
        PM2AMetadataWorkerCreationStatus.NOT_ATTEMPTED,
        PM2AMetadataWorkerCreationStatus.NOT_CREATED,
    }:
        return (
            facts.job_assignment is PM2AMetadataJobAssignmentStatus.NOT_ATTEMPTED
            and facts.request_delivery
            is PM2AMetadataRequestDeliveryStatus.NOT_ATTEMPTED
            and facts.resume_attempts == 0
            and facts.process_exit is PM2AMetadataProcessExitStatus.NOT_CREATED
            and facts.process_exit_before_deadline is None
            and facts.loopback_cleanup is PM2AMetadataLoopbackCleanupStatus.NOT_STARTED
            and facts.worker_claim_sha256 is None
        )
    if facts.worker_creation is PM2AMetadataWorkerCreationStatus.UNKNOWN:
        return (
            facts.job_assignment is PM2AMetadataJobAssignmentStatus.NOT_ATTEMPTED
            and facts.request_delivery
            is PM2AMetadataRequestDeliveryStatus.NOT_ATTEMPTED
            and facts.resume_attempts == 0
            and facts.process_exit is PM2AMetadataProcessExitStatus.UNCONFIRMED
            and facts.process_exit_before_deadline is None
            and facts.loopback_cleanup is PM2AMetadataLoopbackCleanupStatus.NOT_STARTED
        )
    if facts.job_assignment is PM2AMetadataJobAssignmentStatus.NOT_ATTEMPTED:
        return (
            facts.request_delivery is PM2AMetadataRequestDeliveryStatus.NOT_ATTEMPTED
            and facts.resume_attempts == 0
            and facts.process_exit
            in {
                PM2AMetadataProcessExitStatus.EXITED_ZERO,
                PM2AMetadataProcessExitStatus.EXITED_NONZERO,
                PM2AMetadataProcessExitStatus.UNCONFIRMED,
            }
        )
    if facts.job_assignment is not PM2AMetadataJobAssignmentStatus.ASSIGNED:
        return (
            facts.request_delivery is PM2AMetadataRequestDeliveryStatus.NOT_ATTEMPTED
            and facts.resume_attempts == 0
            and facts.process_exit
            in {
                PM2AMetadataProcessExitStatus.EXITED_ZERO,
                PM2AMetadataProcessExitStatus.EXITED_NONZERO,
                PM2AMetadataProcessExitStatus.UNCONFIRMED,
            }
        )
    if facts.request_delivery is not PM2AMetadataRequestDeliveryStatus.DELIVERED:
        return facts.resume_attempts == 0 and facts.process_exit in {
            PM2AMetadataProcessExitStatus.EXITED_ZERO,
            PM2AMetadataProcessExitStatus.EXITED_NONZERO,
            PM2AMetadataProcessExitStatus.UNCONFIRMED,
        }
    if facts.resume_attempts == 0:
        return (
            facts.process_exit
            in {
                PM2AMetadataProcessExitStatus.EXITED_ZERO,
                PM2AMetadataProcessExitStatus.EXITED_NONZERO,
                PM2AMetadataProcessExitStatus.UNCONFIRMED,
            }
            and facts.loopback_cleanup is PM2AMetadataLoopbackCleanupStatus.NOT_STARTED
        )
    return facts.process_exit in {
        PM2AMetadataProcessExitStatus.EXITED_ZERO,
        PM2AMetadataProcessExitStatus.EXITED_NONZERO,
        PM2AMetadataProcessExitStatus.UNCONFIRMED,
    }


def _valid_account_scope_reservation(
    reservation: PMAccountScopeAttemptReservation,
    *,
    verify_source_proof: bool = True,
    deadline_monotonic_ns: int | None = None,
    monotonic_ns: Callable[[], int] | None = None,
) -> bool:
    if type(reservation) is not PMAccountScopeAttemptReservation:
        return False
    session = reservation._authority_session
    ambient = _NATIVE_GIT_IO_DEADLINE.get()
    eff_deadline = (
        deadline_monotonic_ns
        if deadline_monotonic_ns is not None
        else (
            session.acceptance_deadline_monotonic_ns
            if type(session) is _AccountScopeAuthoritySession
            and session.acceptance_deadline_monotonic_ns is not None
            else (ambient[0] if ambient is not None else None)
        )
    )
    eff_clock = (
        monotonic_ns
        if monotonic_ns is not None
        else (
            session.monotonic_ns
            if type(session) is _AccountScopeAuthoritySession
            and session.monotonic_ns is not None
            else (ambient[1] if ambient is not None else None)
        )
    )
    if (
        type(reservation.attempt_id) is not str
        or _ATTEMPT_ID.fullmatch(reservation.attempt_id) is None
        or type(reservation.expected_source_head) is not str
        or _OBJECT_ID.fullmatch(reservation.expected_source_head) is None
        or type(reservation.expected_source_tree) is not str
        or _OBJECT_ID.fullmatch(reservation.expected_source_tree) is None
        or type(reservation.selected_account_fingerprint) is not str
        or _FINGERPRINT.fullmatch(reservation.selected_account_fingerprint) is None
        or type(reservation.attempt_record_sha256) is not str
        or _SHA256.fullmatch(reservation.attempt_record_sha256) is None
        or type(reservation.source) is not _SourceIdentity
        or type(reservation.source.retained_source_proof_json) is not str
        or (
            verify_source_proof
            and not _valid_retained_source_proof(
                reservation.source,
                deadline_monotonic_ns=eff_deadline,
                monotonic_ns=eff_clock,
            )
        )
    ):
        return False
    try:
        expected_directory = _resolve_attempt_root() / (
            f"{_PM_BROKERAGE_ACCOUNT_SCOPE_PROFILE.attempt_prefix}{reservation.attempt_id}"
        )
        directory = reservation.attempt_directory
        directory_info = directory.lstat()
        if (
            not stat.S_ISDIR(directory_info.st_mode)
            or _is_reparse_point(directory_info)
            or directory.resolve(strict=True) != expected_directory.resolve(strict=True)
        ):
            return False
        raw = _read_small_regular_file(
            directory / "attempt.json",
            maximum_bytes=_MAX_METADATA_RESERVATION_BYTES,
        )
        if (
            raw is None
            or hashlib.sha256(raw).hexdigest() != reservation.attempt_record_sha256
        ):
            return False
        material = json.loads(
            raw.decode("ascii"), object_pairs_hook=_unique_json_object
        )
        return (
            type(material) is dict
            and set(material)
            == {
                "schema",
                "attempt_id",
                "expected_source_head",
                "expected_source_tree",
                "consumption",
                "source",
                "reserved_at_utc",
                "selected_account_fingerprint",
                "account_scope_authority",
            }
            and material.get("schema")
            == _PM_BROKERAGE_ACCOUNT_SCOPE_PROFILE.reservation_schema
            and material.get("attempt_id") == reservation.attempt_id
            and material.get("expected_source_head") == reservation.expected_source_head
            and material.get("expected_source_tree") == reservation.expected_source_tree
            and material.get("consumption") == "CONSUMED_ON_RESERVATION"
            and type(material.get("reserved_at_utc")) is str
            and material.get("selected_account_fingerprint")
            == reservation.selected_account_fingerprint
            and material.get("account_scope_authority")
            == _account_scope_authority_material()
            and material.get("source")
            == _source_record(reservation.source, include_metadata_proof=True)
        )
    except (AttributeError, OSError, TypeError, UnicodeDecodeError, ValueError):
        return False


def _valid_metadata_reservation(
    reservation: PM2AMetadataAttemptReservation,
    *,
    verify_source_proof: bool = True,
    deadline_monotonic_ns: int | None = None,
    monotonic_ns: Callable[[], int] | None = None,
) -> bool:
    if not isinstance(reservation, PM2AMetadataAttemptReservation):
        return False
    session = reservation._authority_session
    ambient = _NATIVE_GIT_IO_DEADLINE.get()
    eff_deadline = (
        deadline_monotonic_ns
        if deadline_monotonic_ns is not None
        else (
            session.acceptance_deadline_monotonic_ns
            if type(session) is _PM2AMetadataAuthoritySession
            and session.acceptance_deadline_monotonic_ns is not None
            else (ambient[0] if ambient is not None else None)
        )
    )
    eff_clock = (
        monotonic_ns
        if monotonic_ns is not None
        else (
            session.monotonic_ns
            if type(session) is _PM2AMetadataAuthoritySession
            and session.monotonic_ns is not None
            else (ambient[1] if ambient is not None else None)
        )
    )
    if (
        not isinstance(reservation.attempt_id, str)
        or _ATTEMPT_ID.fullmatch(reservation.attempt_id) is None
        or not isinstance(reservation.expected_source_head, str)
        or _OBJECT_ID.fullmatch(reservation.expected_source_head) is None
        or not isinstance(reservation.expected_source_tree, str)
        or _OBJECT_ID.fullmatch(reservation.expected_source_tree) is None
        or not isinstance(reservation.attempt_record_sha256, str)
        or _SHA256.fullmatch(reservation.attempt_record_sha256) is None
        or not isinstance(reservation.source, _SourceIdentity)
        or type(reservation.source.retained_source_proof_json) is not str
        or (
            verify_source_proof
            and not _valid_retained_source_proof(
                reservation.source,
                deadline_monotonic_ns=eff_deadline,
                monotonic_ns=eff_clock,
            )
        )
    ):
        return False
    try:
        expected_directory = _resolve_attempt_root() / (
            f"{_PM2A_METADATA_PROFILE.attempt_prefix}{reservation.attempt_id}"
        )
        directory = reservation.attempt_directory
        directory_info = directory.lstat()
        if (
            not stat.S_ISDIR(directory_info.st_mode)
            or _is_reparse_point(directory_info)
            or directory.resolve(strict=True) != expected_directory.resolve(strict=True)
        ):
            return False
        record = directory / "attempt.json"
        record_info = record.lstat()
        if (
            not stat.S_ISREG(record_info.st_mode)
            or _is_reparse_point(record_info)
            or record_info.st_size > _MAX_METADATA_RESERVATION_BYTES
        ):
            return False
        with record.open("rb") as stream:
            opened_info = os.fstat(stream.fileno())
            if (
                opened_info.st_dev != record_info.st_dev
                or opened_info.st_ino != record_info.st_ino
                or _is_reparse_point(opened_info)
            ):
                return False
            material = stream.read(_MAX_METADATA_RESERVATION_BYTES + 1)
        if (
            len(material) > _MAX_METADATA_RESERVATION_BYTES
            or hashlib.sha256(material).hexdigest() != reservation.attempt_record_sha256
        ):
            return False
        record_material = json.loads(material.decode("ascii"))
        return (
            isinstance(record_material, dict)
            and record_material.get("schema")
            == _PM2A_METADATA_PROFILE.reservation_schema
            and record_material.get("attempt_id") == reservation.attempt_id
            and record_material.get("expected_source_head")
            == reservation.expected_source_head
            and record_material.get("expected_source_tree")
            == reservation.expected_source_tree
            and record_material.get("consumption") == "CONSUMED_ON_RESERVATION"
            and "selected_account_fingerprint" not in record_material
            and record_material.get("source")
            == _source_record(reservation.source, include_metadata_proof=True)
        )
    except (AttributeError, OSError, TypeError, ValueError):
        return False


def _valid_operational_native_synthetic_reservation(
    reservation: PMOperationalNativeSyntheticReservation,
) -> bool:
    if type(reservation) is not PMOperationalNativeSyntheticReservation:
        return False
    if (
        type(reservation.attempt_id) is not str
        or _ATTEMPT_ID.fullmatch(reservation.attempt_id) is None
        or type(reservation.expected_source_head) is not str
        or _OBJECT_ID.fullmatch(reservation.expected_source_head) is None
        or type(reservation.expected_source_tree) is not str
        or _OBJECT_ID.fullmatch(reservation.expected_source_tree) is None
        or type(reservation.attempt_record_sha256) is not str
        or _SHA256.fullmatch(reservation.attempt_record_sha256) is None
        or type(reservation.source) is not _SourceIdentity
        or not _valid_retained_source_proof(reservation.source)
    ):
        return False
    try:
        expected_directory = _resolve_attempt_root() / (
            f"{_OPERATIONAL_NATIVE_SYNTHETIC_PROFILE.attempt_prefix}{reservation.attempt_id}"
        )
        directory = reservation.attempt_directory
        info = directory.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or _is_reparse_point(info)
            or directory.resolve(strict=True) != expected_directory.resolve(strict=True)
        ):
            return False
        raw = _read_small_regular_file(directory / "attempt.json")
        if (
            raw is None
            or hashlib.sha256(raw).hexdigest() != reservation.attempt_record_sha256
        ):
            return False
        material = json.loads(raw.decode("ascii"))
        return (
            type(material) is dict
            and set(material)
            == {
                "schema",
                "attempt_id",
                "expected_source_head",
                "expected_source_tree",
                "consumption",
                "source",
                "reserved_at_utc",
            }
            and material.get("schema")
            == _OPERATIONAL_NATIVE_SYNTHETIC_PROFILE.reservation_schema
            and material.get("attempt_id") == reservation.attempt_id
            and material.get("expected_source_head") == reservation.expected_source_head
            and material.get("expected_source_tree") == reservation.expected_source_tree
            and material.get("consumption") == "CONSUMED_ON_RESERVATION"
            and material.get("source")
            == _source_record(reservation.source, include_metadata_proof=True)
        )
    except (AttributeError, OSError, TypeError, ValueError, json.JSONDecodeError):
        return False


def _valid_retained_source_proof(
    source: _SourceIdentity,
    *,
    deadline_monotonic_ns: int | None = None,
    monotonic_ns: Callable[[], int] | None = None,
) -> bool:
    if (
        type(source.source_certification_run_id) is not int
        or source.source_certification_run_id <= 0
        or type(source.retained_source_proof_json) is not str
    ):
        return False
    try:
        proof = json.loads(source.retained_source_proof_json)
    except (TypeError, ValueError):
        return False
    if type(proof) is not dict:
        return False
    from scripts.distributed_full import (
        ACTIVE_COVERAGE_SCHEMA,
        FULL_LANE_NAMES,
        source_requires_authenticated_active_coverage,
    )

    from scripts import checkpoint_runner as runner

    try:
        if deadline_monotonic_ns is not None:
            if monotonic_ns is None:
                return False
            with runner.bounded_git_io(deadline_monotonic_ns, monotonic_ns):
                requires_authenticated_coverage = (
                    source_requires_authenticated_active_coverage(
                        Path(source.repository),
                        source.head,
                        expected_tree=source.tree,
                    )
                )
        else:
            requires_authenticated_coverage = (
                source_requires_authenticated_active_coverage(
                    Path(source.repository), source.head, expected_tree=source.tree
                )
            )
    except (OSError, RuntimeError, ValueError, TypeError):
        return False
    expected_schema = (
        "arch152-pm-par7-retained-source-proof/v2"
        if requires_authenticated_coverage
        else "arch152-pm-par7-retained-source-proof/v1"
    )
    active_evidence = proof.get("active_coverage_evidence")
    if requires_authenticated_coverage:
        if type(active_evidence) is not dict:
            return False
        active_artifact = active_evidence.get("active_coverage_artifact")
        source_artifact = active_evidence.get("source_static_artifact")
        lane_artifacts = active_evidence.get("full_lane_artifacts")
        lane_jobs = active_evidence.get("full_lane_jobs")

        def valid_artifact(value: object, expected_name: str) -> bool:
            return (
                type(value) is dict
                and type(value.get("id")) is int
                and value["id"] > 0
                and value.get("name") == expected_name
                and type(value.get("digest")) is str
                and re.fullmatch(r"sha256:[0-9a-f]{64}", value["digest"]) is not None
                and type(value.get("size_in_bytes")) is int
                and value["size_in_bytes"] > 0
                and value.get("expired") is False
                and value.get("run_id") == source.source_certification_run_id
                and value.get("run_attempt") == 1
                and value.get("repository_id") == proof.get("repository_id")
                and value.get("head") == proof.get("certified_head")
                and value.get("branch") == _EXPECTED_BRANCH
            )

        if (
            active_evidence.get("proof_schema") != ACTIVE_COVERAGE_SCHEMA
            or type(active_evidence.get("workflow_id")) is not int
            or active_evidence["workflow_id"] <= 0
            or type(active_evidence.get("active_coverage_report_sha256")) is not str
            or _SHA256.fullmatch(active_evidence["active_coverage_report_sha256"])
            is None
            or not valid_artifact(
                active_artifact,
                "checkpoint-source-gate-active-coverage-from-full",
            )
            or not valid_artifact(source_artifact, "checkpoint-source-gate-static")
            or type(lane_artifacts) is not dict
            or set(lane_artifacts) != set(FULL_LANE_NAMES)
            or any(
                not valid_artifact(
                    lane_artifacts.get(lane),
                    f"canonical-certification-full-{lane}",
                )
                for lane in FULL_LANE_NAMES
            )
            or type(lane_jobs) is not dict
            or set(lane_jobs) != set(FULL_LANE_NAMES)
            or any(
                type(lane_jobs.get(lane)) is not int or lane_jobs[lane] <= 0
                for lane in FULL_LANE_NAMES
            )
            or active_evidence.get("publication_range")
            != proof.get("publication_range")
        ):
            return False
    publication_range = proof.get("publication_range")
    docs_suffix = proof.get("docs_only_descendants")
    return (
        json.dumps(proof, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        == source.retained_source_proof_json
        and proof.get("schema") == expected_schema
        and proof.get("repository") == "callmedraken/ai-trading-bot"
        and type(proof.get("repository_id")) is int
        and proof["repository_id"] > 0
        and type(proof.get("artifact_id")) is int
        and proof["artifact_id"] > 0
        and proof.get("branch") == _EXPECTED_BRANCH
        and proof.get("run_id") == source.source_certification_run_id
        and proof.get("run_attempt") == 1
        and proof.get("checkpoint")
        == "arch152-pm-parallel-portfolio-manager-completion"
        and proof.get("profile") == "full"
        and proof.get("current_head") == source.head
        and proof.get("current_tree") == source.tree
        and type(proof.get("certified_head")) is str
        and _OBJECT_ID.fullmatch(proof["certified_head"]) is not None
        and type(proof.get("certified_tree")) is str
        and _OBJECT_ID.fullmatch(proof["certified_tree"]) is not None
        and type(publication_range) is dict
        and publication_range.get("base") != publication_range.get("head")
        and publication_range.get("head") == proof.get("certified_head")
        and publication_range.get("tree") == proof.get("certified_tree")
        and publication_range.get("branch") == _EXPECTED_BRANCH
        and publication_range.get("source") == "GITHUB_PUSH"
        and type(publication_range.get("changed_paths")) is list
        and bool(publication_range["changed_paths"])
        and type(docs_suffix) is list
        and len(docs_suffix) <= 32
        and type(proof.get("docs_only_path_digest")) is str
        and _SHA256.fullmatch(proof["docs_only_path_digest"]) is not None
    )


def _is_reparse_point(info: os.stat_result) -> bool:
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    attributes = getattr(info, "st_file_attributes", 0)
    return stat.S_ISLNK(info.st_mode) or bool(attributes & reparse_flag)


def _read_small_regular_file(
    path: Path, *, maximum_bytes: int = 16_384
) -> bytes | None:
    try:
        info = path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or _is_reparse_point(info)
            or info.st_size > maximum_bytes
        ):
            return None
        with path.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            if (
                opened.st_dev != info.st_dev
                or opened.st_ino != info.st_ino
                or _is_reparse_point(opened)
            ):
                return None
            raw = stream.read(maximum_bytes + 1)
        return raw if len(raw) <= maximum_bytes else None
    except OSError:
        return None


def _resolve_attempt_root() -> Path:
    root = _ATTEMPT_ROOT.resolve(strict=True)
    if root != _ATTEMPT_ROOT or root.drive.upper() != "F:":
        raise ValueError("attempt root rejected")
    return root


def _evidence_material(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    source: _SourceIdentity,
    source_stable: bool,
    status: QualificationAttemptStatus,
    reason: str,
    attempt_record_sha256: str,
    selected_account_fingerprint: str,
    schema_result: CurrentReadSchemaQualification | None,
    observation: PortfolioObservation | None,
    observation_error: str | None,
    counts: _AttemptCounts,
) -> dict[str, object]:
    read_counts = dict(counts.read_tool_invocation_counts)
    if observation is not None:
        quotes_available = sum(
            position.current_price is not None for position in observation.positions
        )
        fresh_quotes = sum(
            position.current_price is not None
            and position.price_observed_at is not None
            and observation.observed_at >= position.price_observed_at
            and observation.observed_at - position.price_observed_at <= _QUOTE_MAX_AGE
            for position in observation.positions
        )
        conditions = sorted(item.value for item in observation.conditions)
        order_scope = observation.coverage.order_scope.value
        account_fingerprint = observation.account_fingerprint
        account_bound = observation.coverage.account_bound
        pagination_complete = observation.coverage.pagination_complete
        cash_available = observation.cash is not None
        buying_power_available = observation.buying_power is not None
        unleveraged_buying_power_available = (
            observation.unleveraged_buying_power is not None
        )
    else:
        quotes_available = 0
        fresh_quotes = 0
        conditions = [observation_error or _safe_reason(reason, "UNKNOWN")]
        order_scope = "SCHEMA_ONLY_UNPROVEN"
        account_fingerprint = None
        account_bound = False
        pagination_complete = False
        cash_available = None
        buying_power_available = None
        unleveraged_buying_power_available = None
    if schema_result is None:
        schema = None
    else:
        schema = {
            "status": schema_result.status.value,
            "tools_list_pages": schema_result.tools_list_pages,
            "pagination_complete": schema_result.pagination_complete,
            "quarantined_tool_count": schema_result.quarantined_tool_count,
            "order_scope": schema_result.order_scope.value,
            "read_tools": [
                {
                    "name": tool.name,
                    "advertised": tool.advertised,
                    "input_schema_sha256": tool.input_schema_sha256,
                    "output_schema_sha256": tool.output_schema_sha256,
                    "input_arguments_complete": tool.input_arguments_complete,
                    "arguments": [
                        {
                            "name": argument.name,
                            "required": argument.required,
                            "types": argument.types,
                        }
                        for argument in tool.arguments
                    ],
                    "account_argument_status": tool.account_argument_status.value,
                    "pagination_arguments": tool.pagination_arguments,
                    "order_filter_arguments": tool.order_filter_arguments,
                    "result_schema_shape_complete": tool.result_schema_shape_complete,
                    "result_account_binding_paths": tool.result_account_binding_paths,
                    "result_pagination_paths": tool.result_pagination_paths,
                }
                for tool in schema_result.read_tools
            ],
        }
    invoked = [name for name in READ_TOOLS if read_counts[name] > 0]
    return {
        "schema": "arch152-pm2a-read-qualification-evidence/v1",
        "attempt_id": attempt_id,
        "expected_source_head": expected_source_head,
        "expected_source_tree": expected_source_tree,
        "source": _source_record(source),
        "attempt_record_sha256": attempt_record_sha256,
        "source_stable_after_attempt": source_stable,
        "status": status.value,
        "reason": _safe_reason(reason, "QUALIFICATION_FAILED"),
        "account_fingerprint": account_fingerprint or selected_account_fingerprint,
        "observed_account_count": counts.observed_account_count,
        "eligible_account_count": counts.eligible_account_count,
        "selected_account_bound": account_bound,
        "provider_attempts": {
            "oauth_factory_attempts": counts.oauth_factory_attempts,
            "mcp_session_open_attempts": counts.mcp_session_open_attempts,
            "tools_list_call_attempts": counts.tools_list_call_attempts,
            "tools_list_pages_received": counts.tools_list_pages_received,
        },
        "read_tools_invoked": invoked,
        "read_tool_invocation_counts": read_counts,
        "position_pages": {
            "attempts": counts.position_page_attempts,
            "received": counts.position_pages_received,
            "rows": counts.position_rows_received,
        },
        "order_pages": {
            "attempts": counts.order_page_attempts,
            "received": counts.order_pages_received,
            "rows": counts.order_rows_received,
        },
        "pagination_complete": pagination_complete,
        "quotes_available_positions": quotes_available,
        "quotes_fresh_positions": fresh_quotes,
        "cash_available": cash_available,
        "buying_power_available": buying_power_available,
        "unleveraged_buying_power_available": unleveraged_buying_power_available,
        "cash_reservation_semantics": "UNKNOWN",
        "order_scope": order_scope,
        "unknown_or_incomplete_conditions": conditions,
        "effect_attempts": {
            "review": 0,
            "placement": 0,
            "cancellation": 0,
            "transfer": 0,
            "other": 0,
        },
        "schema_qualification": schema,
    }


def _schema_supports_current_read_surface(
    result: CurrentReadSchemaQualification,
) -> bool:
    """Require schemas to accept the exact static first-call argument sets."""
    if result.status is not SchemaQualificationStatus.COMPLETE:
        return False
    tools = {item.name: item for item in result.read_tools if item.advertised}
    if set(tools) != set(READ_TOOLS) or set(_STATIC_FIRST_CALL_ARGUMENTS) != set(
        READ_TOOLS
    ):
        return False
    expected_argument_types = {
        "get_accounts": {},
        "get_portfolio": {"account_number": {"string"}},
        "get_equity_positions": {
            "account_number": {"string"},
            "cursor": {"string"},
        },
        "get_equity_quotes": {"symbols": {"array"}},
        "get_equity_orders": {
            "account_number": {"string"},
            "cursor": {"string"},
            "placed_agent": {"string"},
            "created_at_gte": {"string"},
        },
    }
    for name, expected in expected_argument_types.items():
        fact = tools[name]
        if not fact.input_arguments_complete:
            return False
        actual = {item.name: item for item in fact.arguments}
        if any(
            argument not in actual
            or not types.issubset(set(actual[argument].types or ()))
            for argument, types in expected.items()
        ):
            return False
        if any(
            argument.required
            and argument.name not in _STATIC_FIRST_CALL_ARGUMENTS[name]
            for argument in fact.arguments
        ):
            return False
    for name in ("get_accounts", "get_portfolio"):
        fact = tools[name]
        paths = fact.result_account_binding_paths
        if paths is None or not any(
            path.rsplit(".", 1)[-1] == "account_number" for path in paths
        ):
            return False
    for name, row_name in (
        ("get_equity_positions", "positions"),
        ("get_equity_orders", "orders"),
    ):
        fact = tools[name]
        account_paths = fact.result_account_binding_paths
        page_paths = fact.result_pagination_paths
        if (
            not fact.result_schema_shape_complete
            or account_paths is None
            or not any(
                path.rsplit(".", 1)[-1] == "account_number" and row_name in path
                for path in account_paths
            )
            or page_paths is None
            or not any(
                path.rsplit(".", 1)[-1] in {"next", "next_cursor", "nextCursor"}
                for path in page_paths
            )
        ):
            return False
    return all(item.result_schema_shape_complete for item in tools.values())


def account_scope_schema_fingerprint_baseline() -> tuple[tuple[str, str, str], ...]:
    """Return the immutable ten-digest baseline reviewed for account scope."""
    return tuple(
        (name, pair[0], pair[1]) for name, pair in _ACCOUNT_SCOPE_SCHEMA_FINGERPRINTS
    )


def account_scope_schema_fingerprints_match(
    result: CurrentReadSchemaQualification,
    *,
    approved_baseline: tuple[tuple[str, str, str], ...] | None = None,
) -> bool:
    """Match live schema digests to the fixed baseline (fixture seam for tests)."""
    baseline = (
        account_scope_schema_fingerprint_baseline()
        if approved_baseline is None
        else approved_baseline
    )
    if (
        type(result) is not CurrentReadSchemaQualification
        or type(baseline) is not tuple
        or len(baseline) != len(READ_TOOLS)
    ):
        return False
    expected: dict[str, tuple[str, str]] = {}
    for item in baseline:
        if (
            type(item) is not tuple
            or len(item) != 3
            or any(
                type(value) is not str or _SHA256.fullmatch(value) is None
                for value in item[1:]
            )
            or item[0] not in READ_TOOLS
            or item[0] in expected
        ):
            return False
        expected[item[0]] = (item[1], item[2])
    observed = {item.name: item for item in result.read_tools}
    return (
        result.status is SchemaQualificationStatus.COMPLETE
        and result.pagination_complete is True
        and set(expected) == set(READ_TOOLS)
        and set(observed) == set(READ_TOOLS)
        and all(
            observed[name].advertised
            and observed[name].input_schema_sha256 == expected[name][0]
            and observed[name].output_schema_sha256 == expected[name][1]
            for name in READ_TOOLS
        )
    )


def account_scope_schema_facts_compatible(
    result: CurrentReadSchemaQualification,
) -> bool:
    """Check captured tool facts against account-scope's first-call policy."""
    if (
        type(result) is not CurrentReadSchemaQualification
        or result.status is not SchemaQualificationStatus.COMPLETE
        or result.pagination_complete is not True
        or len(result.read_tools) != len(READ_TOOLS)
    ):
        return False
    required_arguments = {
        "get_accounts": frozenset(),
        "get_portfolio": frozenset({"account_number"}),
        "get_equity_positions": frozenset({"account_number"}),
        "get_equity_quotes": frozenset({"symbols"}),
        "get_equity_orders": frozenset({"account_number"}),
    }
    argument_types = {
        "get_portfolio": {"account_number": {"string"}},
        "get_equity_positions": {
            "account_number": {"string"},
            "cursor": {"string"},
        },
        "get_equity_quotes": {"symbols": {"array"}},
        "get_equity_orders": {
            "account_number": {"string"},
            "cursor": {"string"},
        },
    }
    for fact in result.read_tools:
        expected = required_arguments.get(fact.name)
        if (
            expected is None
            or not fact.advertised
            or not fact.input_arguments_complete
            or not fact.result_schema_shape_complete
        ):
            return False
        arguments = {item.name: item for item in fact.arguments}
        if {item.name for item in fact.arguments if item.required} != expected:
            return False
        if any(
            name not in arguments
            or arguments[name].types is None
            or not types.issubset(set(arguments[name].types))
            for name, types in argument_types.get(fact.name, {}).items()
        ):
            return False
    return True


def _merge_transport_counts(counts: _AttemptCounts, transport: object) -> None:
    provider = getattr(transport, "_provider_attempt_counts", ())
    for name, value in provider:
        if name == "oauth_factory_attempts":
            counts.oauth_factory_attempts += value
        elif name == "mcp_session_open_attempts":
            counts.mcp_session_open_attempts += value
        elif name == "tools_list_call_attempts":
            counts.tools_list_call_attempts += value
        elif name == "tools_list_pages_received":
            counts.tools_list_pages_received += value


def _make_read_transport(
    oauth_factory: Callable[[], object],
) -> RobinhoodCurrentReadTransport:
    return RobinhoodCurrentReadTransport(oauth_factory)


def _write_once(path: Path, material: Mapping[str, object]) -> tuple[Path, str]:
    raw = (
        json.dumps(
            material,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        + "\n"
    ).encode("ascii")
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    return path, hashlib.sha256(raw).hexdigest()


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _git_text(root: Path, *arguments: str) -> str:
    timeout_seconds = 15.0
    deadline = _NATIVE_GIT_IO_DEADLINE.get()
    if deadline is not None:
        deadline_ns, clock = deadline
        now = _native_monotonic_value(clock)
        if now is None or now >= deadline_ns:
            raise TimeoutError("native Git I/O deadline expired")
        timeout_seconds = min(timeout_seconds, (deadline_ns - now) / 1_000_000_000)
    result = subprocess.run(
        ("git", "-C", str(root), *arguments),
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout_seconds,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"},
    )
    if deadline is not None:
        deadline_ns, clock = deadline
        now = _native_monotonic_value(clock)
        if now is None or now >= deadline_ns:
            raise TimeoutError("native Git I/O deadline expired")
    if result.returncode != 0:
        raise ValueError("source identity unavailable")
    return result.stdout.strip()


def _git_status(root: Path, *arguments: str) -> int:
    timeout_seconds = 15.0
    deadline = _NATIVE_GIT_IO_DEADLINE.get()
    if deadline is not None:
        deadline_ns, clock = deadline
        now = _native_monotonic_value(clock)
        if now is None or now >= deadline_ns:
            raise TimeoutError("native Git I/O deadline expired")
        timeout_seconds = min(timeout_seconds, (deadline_ns - now) / 1_000_000_000)
    result = subprocess.run(
        ("git", "-C", str(root), *arguments),
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout_seconds,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"},
    )
    if deadline is not None:
        deadline_ns, clock = deadline
        now = _native_monotonic_value(clock)
        if now is None or now >= deadline_ns:
            raise TimeoutError("native Git I/O deadline expired")
    return result.returncode


def _safe_reason(value: str, fallback: str) -> str:
    return value if _SAFE_REASON.fullmatch(value) else fallback
