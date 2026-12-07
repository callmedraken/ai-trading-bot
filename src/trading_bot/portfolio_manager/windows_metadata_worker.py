"""Inert wire contract for the PM metadata containment worker.

This module deliberately has no provider factory, OAuth composition, native
handle access, command-line entry point, or application binding. A separately
reviewed composition must supply the worker operation before provider access
can occur.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields
from typing import Final, Protocol
from urllib.parse import urlsplit

from trading_bot.portfolio_manager.qualification_attempt import (
    _ACCOUNT_SCOPE_OUTCOME_REASONS,
    _METADATA_OUTCOME_REASONS,
    READ_TOOLS,
    PM2AMetadataAttemptOutcome,
    PM2AMetadataAttemptReservation,
    PM2AMetadataToolClassification,
    PMAccountScopeAttemptOutcome,
    PMAccountScopeAttemptReservation,
    PMAccountScopeTransportDiagnostics,
    _claim_pm2a_metadata_worker_attempt_from_parent_witness,
    _claim_pm_account_scope_worker_attempt_from_parent_witness,
    _pm2a_metadata_worker_claim_sha256_from_parent_witness,
    _pm_account_scope_worker_claim_sha256_from_parent_witness,
    _valid_account_scope_reservation,
    _valid_account_scope_transport_diagnostics,
    _valid_metadata_reservation,
    claim_pm2a_metadata_worker_attempt,
)
from trading_bot.robinhood_mcp.current_read_schema_qualification import (
    ArgumentSchemaFact,
    CurrentReadSchemaQualification,
    OrderScopeQualification,
    ReadToolSchemaFact,
    SchemaFieldStatus,
    SchemaQualificationStatus,
)

WORKER_REQUEST_SCHEMA: Final = "arch152-pm2a-metadata-worker-request/v1"
WORKER_REPLY_SCHEMA: Final = "arch152-pm2a-metadata-worker-reply/v1"
MAX_REQUEST_FRAME_BYTES: Final = 4096
MAX_REPLY_FRAME_BYTES: Final = 16_384
_MAX_REQUEST_BYTES: Final = MAX_REQUEST_FRAME_BYTES
_MAX_REPLY_BYTES: Final = MAX_REPLY_FRAME_BYTES
_ATTEMPT_ID = re.compile(r"[0-9a-f]{32}\Z")
_OBJECT_ID = re.compile(r"[0-9a-f]{40}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_WORKER_WITNESS_ISSUER = object()
ACCOUNT_SCOPE_WORKER_REQUEST_SCHEMA: Final = (
    "arch152-pm-account-scope-worker-request/v1"
)
ACCOUNT_SCOPE_WORKER_REPLY_SCHEMA: Final = "arch152-pm-account-scope-worker-reply/v2"


class MetadataWorkerProtocolError(ValueError):
    """A worker request or reply failed its closed protocol."""


@dataclass(frozen=True, slots=True)
class MetadataWorkerRequest:
    attempt_id: str
    expected_source_head: str
    expected_source_tree: str
    source_certification_run_id: int
    attempt_record_sha256: str
    deadline_monotonic_ns: int
    loopback_redirect_uri: str | None

    def __post_init__(self) -> None:
        if (
            type(self.attempt_id) is not str
            or _ATTEMPT_ID.fullmatch(self.attempt_id) is None
            or type(self.expected_source_head) is not str
            or _OBJECT_ID.fullmatch(self.expected_source_head) is None
            or type(self.expected_source_tree) is not str
            or _OBJECT_ID.fullmatch(self.expected_source_tree) is None
            or type(self.source_certification_run_id) is not int
            or self.source_certification_run_id <= 0
            or type(self.attempt_record_sha256) is not str
            or _SHA256.fullmatch(self.attempt_record_sha256) is None
            or type(self.deadline_monotonic_ns) is not int
            or self.deadline_monotonic_ns <= 0
            or (
                self.loopback_redirect_uri is not None
                and not _valid_loopback_redirect_uri(self.loopback_redirect_uri)
            )
        ):
            raise MetadataWorkerProtocolError("worker request rejected")


@dataclass(frozen=True, slots=True)
class MetadataWorkerReply:
    attempt_id: str
    expected_source_head: str
    expected_source_tree: str
    source_certification_run_id: int
    attempt_record_sha256: str
    worker_claim_sha256: str
    outcome: PM2AMetadataAttemptOutcome


@dataclass(frozen=True, slots=True)
class AccountScopeWorkerRequest:
    attempt_id: str
    expected_source_head: str
    expected_source_tree: str
    source_certification_run_id: int
    selected_account_fingerprint: str
    attempt_record_sha256: str
    deadline_monotonic_ns: int


@dataclass(frozen=True, slots=True)
class AccountScopeWorkerReply:
    attempt_id: str
    expected_source_head: str
    expected_source_tree: str
    source_certification_run_id: int
    selected_account_fingerprint: str
    attempt_record_sha256: str
    worker_claim_sha256: str
    outcome: PMAccountScopeAttemptOutcome


@dataclass(frozen=True, slots=True)
class _AccountScopeWorkerSourceWitness:
    attempt_id: str
    expected_source_head: str
    expected_source_tree: str
    source_certification_run_id: int
    selected_account_fingerprint: str
    attempt_record_sha256: str
    worker_claim_sha256: str
    deadline_monotonic_ns: int
    source_root: str
    runtime_fingerprint: str
    entry_sha256: str
    executable_sha256: str
    parent_source_verified: bool
    _issuer: object


@dataclass(frozen=True, slots=True)
class _MetadataWorkerSourceWitness:
    """Private source/runtime identity carried from the suspended parent."""

    attempt_id: str
    expected_source_head: str
    expected_source_tree: str
    source_certification_run_id: int
    attempt_record_sha256: str
    worker_claim_sha256: str
    deadline_monotonic_ns: int
    loopback_redirect_uri: str | None
    source_root: str
    runtime_fingerprint: str
    entry_sha256: str
    executable_sha256: str
    parent_source_verified: bool
    _issuer: object


def _valid_worker_source_witness(
    reservation: PM2AMetadataAttemptReservation,
    witness: object,
) -> bool:
    return (
        type(witness) is _MetadataWorkerSourceWitness
        and witness._issuer is _WORKER_WITNESS_ISSUER
        and witness.parent_source_verified is True
        and _valid_metadata_reservation(reservation, verify_source_proof=False)
        and witness.attempt_id == reservation.attempt_id
        and witness.expected_source_head == reservation.expected_source_head
        and witness.expected_source_tree == reservation.expected_source_tree
        and witness.source_certification_run_id
        == reservation.source.source_certification_run_id
        and witness.attempt_record_sha256 == reservation.attempt_record_sha256
        and witness.worker_claim_sha256
        == _pm2a_metadata_worker_claim_sha256_from_parent_witness(reservation)
        and type(witness.deadline_monotonic_ns) is int
        and witness.deadline_monotonic_ns > 0
        and (
            witness.loopback_redirect_uri is None
            or _valid_loopback_redirect_uri(witness.loopback_redirect_uri)
        )
        and type(witness.source_root) is str
        and os.path.normcase(witness.source_root)
        == os.path.normcase(str(reservation.source.repository))
        and type(witness.runtime_fingerprint) is str
        and _SHA256.fullmatch(witness.runtime_fingerprint) is not None
        and type(witness.entry_sha256) is str
        and _SHA256.fullmatch(witness.entry_sha256) is not None
        and type(witness.executable_sha256) is str
        and _SHA256.fullmatch(witness.executable_sha256) is not None
    )


def encode_metadata_worker_reply(reply: MetadataWorkerReply) -> bytes:
    if type(reply) is not MetadataWorkerReply:
        raise MetadataWorkerProtocolError("worker reply type rejected")
    _validate_reply_identity(reply)
    outcome = reply.outcome
    if (
        type(outcome) is not PM2AMetadataAttemptOutcome
        or outcome.containment is not None
    ):
        raise MetadataWorkerProtocolError("worker reply outcome rejected")
    if (
        type(outcome.status) is not str
        or outcome.status not in _METADATA_OUTCOME_REASONS
        or type(outcome.reason) is not str
        or outcome.reason not in _METADATA_OUTCOME_REASONS[outcome.status]
        or not _safe_reply_outcome(outcome)
    ):
        raise MetadataWorkerProtocolError("worker reply outcome is not sanitized")
    material = {
        "schema": WORKER_REPLY_SCHEMA,
        "attempt_id": reply.attempt_id,
        "expected_source_head": reply.expected_source_head,
        "expected_source_tree": reply.expected_source_tree,
        "source_certification_run_id": reply.source_certification_run_id,
        "attempt_record_sha256": reply.attempt_record_sha256,
        "worker_claim_sha256": reply.worker_claim_sha256,
        "outcome": _outcome_material(outcome),
    }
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
    if len(raw) > _MAX_REPLY_BYTES:
        raise MetadataWorkerProtocolError("worker reply exceeds its byte bound")
    return raw


def decode_metadata_worker_reply(raw: bytes) -> MetadataWorkerReply:
    if (
        type(raw) is not bytes
        or not raw
        or len(raw) > _MAX_REPLY_BYTES
        or not raw.endswith(b"\n")
        or b"\n" in raw[:-1]
    ):
        raise MetadataWorkerProtocolError("worker reply frame rejected")
    try:
        material = json.loads(
            raw[:-1].decode("ascii"), object_pairs_hook=_unique_object
        )
        expected = {
            "schema",
            "attempt_id",
            "expected_source_head",
            "expected_source_tree",
            "source_certification_run_id",
            "attempt_record_sha256",
            "worker_claim_sha256",
            "outcome",
        }
        if type(material) is not dict or set(material) != expected:
            raise ValueError
        if material["schema"] != WORKER_REPLY_SCHEMA:
            raise ValueError
        reply = MetadataWorkerReply(
            attempt_id=material["attempt_id"],
            expected_source_head=material["expected_source_head"],
            expected_source_tree=material["expected_source_tree"],
            source_certification_run_id=material["source_certification_run_id"],
            attempt_record_sha256=material["attempt_record_sha256"],
            worker_claim_sha256=material["worker_claim_sha256"],
            outcome=_outcome_from_material(material["outcome"]),
        )
    except (KeyError, TypeError, ValueError, MetadataWorkerProtocolError):
        raise MetadataWorkerProtocolError("worker reply fields rejected") from None
    if encode_metadata_worker_reply(reply) != raw:
        raise MetadataWorkerProtocolError("worker reply is not canonical")
    return reply


class MetadataWorkerOperation(Protocol):
    def __call__(
        self,
        reservation: PM2AMetadataAttemptReservation,
        deadline_monotonic_ns: int,
    ) -> PM2AMetadataAttemptOutcome: ...


def encode_metadata_worker_request(request: MetadataWorkerRequest) -> bytes:
    if type(request) is not MetadataWorkerRequest:
        raise MetadataWorkerProtocolError("worker request type rejected")
    material = {
        "schema": WORKER_REQUEST_SCHEMA,
        "attempt_id": request.attempt_id,
        "expected_source_head": request.expected_source_head,
        "expected_source_tree": request.expected_source_tree,
        "source_certification_run_id": request.source_certification_run_id,
        "attempt_record_sha256": request.attempt_record_sha256,
        "deadline_monotonic_ns": request.deadline_monotonic_ns,
        "loopback_redirect_uri": request.loopback_redirect_uri,
    }
    encoded = (
        json.dumps(
            material,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        + "\n"
    ).encode("ascii")
    if len(encoded) > _MAX_REQUEST_BYTES:
        raise MetadataWorkerProtocolError("worker request exceeds its byte bound")
    return encoded


def decode_metadata_worker_request(raw: bytes) -> MetadataWorkerRequest:
    if type(raw) is not bytes or not raw or len(raw) > _MAX_REQUEST_BYTES:
        raise MetadataWorkerProtocolError("worker request bytes rejected")
    try:
        material = json.loads(raw.decode("ascii"))
    except (UnicodeDecodeError, ValueError):
        raise MetadataWorkerProtocolError("worker request encoding rejected") from None
    expected = {
        "schema",
        "attempt_id",
        "expected_source_head",
        "expected_source_tree",
        "source_certification_run_id",
        "attempt_record_sha256",
        "deadline_monotonic_ns",
        "loopback_redirect_uri",
    }
    if (
        type(material) is not dict
        or set(material) != expected
        or material.get("schema") != WORKER_REQUEST_SCHEMA
    ):
        raise MetadataWorkerProtocolError("worker request fields rejected")
    try:
        request = MetadataWorkerRequest(
            attempt_id=material["attempt_id"],
            expected_source_head=material["expected_source_head"],
            expected_source_tree=material["expected_source_tree"],
            source_certification_run_id=material["source_certification_run_id"],
            attempt_record_sha256=material["attempt_record_sha256"],
            deadline_monotonic_ns=material["deadline_monotonic_ns"],
            loopback_redirect_uri=material["loopback_redirect_uri"],
        )
    except (KeyError, TypeError, MetadataWorkerProtocolError):
        raise MetadataWorkerProtocolError("worker request values rejected") from None
    if encode_metadata_worker_request(request) != raw:
        raise MetadataWorkerProtocolError("worker request is not canonical")
    return request


def encode_account_scope_worker_request(
    request: AccountScopeWorkerRequest,
) -> bytes:
    if type(request) is not AccountScopeWorkerRequest:
        raise MetadataWorkerProtocolError("account-scope request type rejected")
    material = {
        "schema": ACCOUNT_SCOPE_WORKER_REQUEST_SCHEMA,
        "attempt_id": request.attempt_id,
        "expected_source_head": request.expected_source_head,
        "expected_source_tree": request.expected_source_tree,
        "source_certification_run_id": request.source_certification_run_id,
        "selected_account_fingerprint": request.selected_account_fingerprint,
        "attempt_record_sha256": request.attempt_record_sha256,
        "deadline_monotonic_ns": request.deadline_monotonic_ns,
    }
    _validate_account_scope_identity(material)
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
    if len(raw) > _MAX_REQUEST_BYTES:
        raise MetadataWorkerProtocolError("account-scope request exceeds its bound")
    return raw


def decode_account_scope_worker_request(raw: bytes) -> AccountScopeWorkerRequest:
    expected = {
        "schema",
        "attempt_id",
        "expected_source_head",
        "expected_source_tree",
        "source_certification_run_id",
        "selected_account_fingerprint",
        "attempt_record_sha256",
        "deadline_monotonic_ns",
    }
    if (
        type(raw) is not bytes
        or not raw
        or len(raw) > _MAX_REQUEST_BYTES
        or not raw.endswith(b"\n")
        or b"\n" in raw[:-1]
    ):
        raise MetadataWorkerProtocolError("account-scope request frame rejected")
    try:
        material = json.loads(
            raw[:-1].decode("ascii"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
        if type(material) is not dict or set(material) != expected:
            raise ValueError
        request = AccountScopeWorkerRequest(
            attempt_id=material["attempt_id"],
            expected_source_head=material["expected_source_head"],
            expected_source_tree=material["expected_source_tree"],
            source_certification_run_id=material["source_certification_run_id"],
            selected_account_fingerprint=material["selected_account_fingerprint"],
            attempt_record_sha256=material["attempt_record_sha256"],
            deadline_monotonic_ns=material["deadline_monotonic_ns"],
        )
        encode_account_scope_worker_request(request)
    except (KeyError, TypeError, UnicodeDecodeError, ValueError):
        raise MetadataWorkerProtocolError("account-scope request rejected") from None
    if encode_account_scope_worker_request(request) != raw:
        raise MetadataWorkerProtocolError("account-scope request is not canonical")
    return request


def encode_account_scope_worker_reply(reply: AccountScopeWorkerReply) -> bytes:
    if type(reply) is not AccountScopeWorkerReply:
        raise MetadataWorkerProtocolError("account-scope reply type rejected")
    material = {
        "schema": ACCOUNT_SCOPE_WORKER_REPLY_SCHEMA,
        "attempt_id": reply.attempt_id,
        "expected_source_head": reply.expected_source_head,
        "expected_source_tree": reply.expected_source_tree,
        "source_certification_run_id": reply.source_certification_run_id,
        "selected_account_fingerprint": reply.selected_account_fingerprint,
        "attempt_record_sha256": reply.attempt_record_sha256,
        "worker_claim_sha256": reply.worker_claim_sha256,
        "outcome": _account_scope_outcome_material(reply.outcome),
    }
    _validate_account_scope_reply_identity(material)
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
    if len(raw) > _MAX_REPLY_BYTES:
        raise MetadataWorkerProtocolError("account-scope reply exceeds its bound")
    return raw


def decode_account_scope_worker_reply(raw: bytes) -> AccountScopeWorkerReply:
    expected = {
        "schema",
        "attempt_id",
        "expected_source_head",
        "expected_source_tree",
        "source_certification_run_id",
        "selected_account_fingerprint",
        "attempt_record_sha256",
        "worker_claim_sha256",
        "outcome",
    }
    if (
        type(raw) is not bytes
        or not raw
        or len(raw) > _MAX_REPLY_BYTES
        or not raw.endswith(b"\n")
        or b"\n" in raw[:-1]
    ):
        raise MetadataWorkerProtocolError("account-scope reply frame rejected")
    try:
        material = json.loads(
            raw[:-1].decode("ascii"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
        if (
            type(material) is not dict
            or set(material) != expected
            or material["schema"] != ACCOUNT_SCOPE_WORKER_REPLY_SCHEMA
        ):
            raise ValueError
        reply = AccountScopeWorkerReply(
            attempt_id=material["attempt_id"],
            expected_source_head=material["expected_source_head"],
            expected_source_tree=material["expected_source_tree"],
            source_certification_run_id=material["source_certification_run_id"],
            selected_account_fingerprint=material["selected_account_fingerprint"],
            attempt_record_sha256=material["attempt_record_sha256"],
            worker_claim_sha256=material["worker_claim_sha256"],
            outcome=_account_scope_outcome_from_material(material["outcome"]),
        )
    except (KeyError, TypeError, UnicodeDecodeError, ValueError):
        raise MetadataWorkerProtocolError("account-scope reply rejected") from None
    if encode_account_scope_worker_reply(reply) != raw:
        raise MetadataWorkerProtocolError("account-scope reply is not canonical")
    return reply


def _account_scope_outcome_material(
    outcome: PMAccountScopeAttemptOutcome,
) -> dict[str, object]:
    if (
        type(outcome) is not PMAccountScopeAttemptOutcome
        or outcome.containment is not None
        or type(outcome.status) is not str
        or outcome.status not in _ACCOUNT_SCOPE_OUTCOME_REASONS
        or type(outcome.reason) is not str
        or outcome.reason not in _ACCOUNT_SCOPE_OUTCOME_REASONS[outcome.status]
        or not _safe_account_scope_outcome(outcome)
    ):
        raise MetadataWorkerProtocolError("account-scope outcome rejected")
    return {
        field.name: (
            getattr(outcome, field.name).to_dict()
            if field.name == "transport_diagnostics"
            else getattr(outcome, field.name)
        )
        for field in fields(PMAccountScopeAttemptOutcome)
        if field.name != "containment"
    }


def _account_scope_outcome_from_material(value: object) -> PMAccountScopeAttemptOutcome:
    expected = {field.name for field in fields(PMAccountScopeAttemptOutcome)} - {
        "containment"
    }
    if type(value) is not dict or set(value) != expected:
        raise ValueError("account-scope outcome fields rejected")
    decoded = dict(value)
    decoded["transport_diagnostics"] = PMAccountScopeTransportDiagnostics.from_material(
        decoded["transport_diagnostics"]
    )
    outcome = PMAccountScopeAttemptOutcome(
        **decoded,
        containment=None,
    )
    _account_scope_outcome_material(outcome)
    return outcome


def _safe_account_scope_outcome(
    outcome: PMAccountScopeAttemptOutcome,
) -> bool:
    integer_values = (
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
    boolean_values = (
        outcome.source_stable,
        outcome.account_selection_bound,
        outcome.request_counts_exact,
        outcome.schema_counts_exact,
        outcome.position_feed_complete,
        outcome.order_feed_complete,
    )
    return (
        all(type(value) is int and value >= 0 for value in integer_values)
        and all(type(value) is bool for value in boolean_values)
        and all(
            value is None or type(value) is bool
            for value in (
                outcome.portfolio_values_available,
                outcome.quotes_fresh,
                outcome.portfolio_echo_observed,
                outcome.position_echo_observed,
                outcome.order_echo_observed,
            )
        )
        and type(outcome.schema_status) is str
        and outcome.schema_status
        in {"NOT_ATTEMPTED", "INCOMPLETE", "MALFORMED", "MISMATCH", "MATCHED"}
        and type(outcome.raw_response_correlation_status) is str
        and outcome.raw_response_correlation_status
        in {
            "VERIFIED_FOR_RECEIVED_RESPONSES",
            "NOT_ESTABLISHED",
            "REJECTED",
        }
        and _valid_account_scope_transport_diagnostics(outcome.transport_diagnostics)
        and outcome.schema_pages <= 20
        and outcome.tools_list_call_attempts <= 20
        and outcome.schema_pages <= outcome.tools_list_call_attempts
        and outcome.schema_tool_count <= len(READ_TOOLS)
        and outcome.read_tool_call_count <= 58
        and outcome.read_tool_response_count <= outcome.read_tool_call_count
        and outcome.account_call_attempts <= 1
        and outcome.portfolio_call_attempts <= 1
        and outcome.position_call_attempts <= 3
        and outcome.order_call_attempts <= 3
        and outcome.quote_call_attempts <= 50
        and outcome.account_responses <= outcome.account_call_attempts
        and outcome.portfolio_responses <= outcome.portfolio_call_attempts
        and outcome.position_responses <= outcome.position_call_attempts
        and outcome.order_responses <= outcome.order_call_attempts
        and outcome.quote_responses <= outcome.quote_call_attempts
        and outcome.read_tool_call_count
        == sum(
            (
                outcome.account_call_attempts,
                outcome.portfolio_call_attempts,
                outcome.position_call_attempts,
                outcome.order_call_attempts,
                outcome.quote_call_attempts,
            )
        )
        and outcome.read_tool_response_count
        == sum(
            (
                outcome.account_responses,
                outcome.portfolio_responses,
                outcome.position_responses,
                outcome.order_responses,
                outcome.quote_responses,
            )
        )
        and outcome.account_bound_call_count
        == outcome.portfolio_call_attempts
        + outcome.position_call_attempts
        + outcome.order_call_attempts
        and outcome.account_bound_call_count <= outcome.read_tool_call_count
        and outcome.account_count <= 100
        and outcome.eligible_account_count <= outcome.account_count
        and outcome.position_pages <= 3
        and outcome.position_count <= 1000
        and outcome.order_pages <= 3
        and outcome.order_count <= 300
        and outcome.quote_call_count <= 50
        and (
            outcome.status != "CAPTURED_FOR_REVIEW"
            or (
                outcome.source_stable
                and outcome.schema_status == "MATCHED"
                and outcome.schema_pages >= 1
                and outcome.tools_list_call_attempts == outcome.schema_pages
                and outcome.schema_tool_count == len(READ_TOOLS)
                and outcome.account_selection_bound
                and outcome.raw_response_correlation_status
                == "VERIFIED_FOR_RECEIVED_RESPONSES"
                and outcome.read_tool_call_count == outcome.read_tool_response_count
                and outcome.account_call_attempts == 1
                and outcome.account_responses == 1
                and outcome.portfolio_call_attempts == 1
                and outcome.portfolio_responses == 1
                and outcome.position_call_attempts == outcome.position_responses
                and outcome.order_call_attempts == outcome.order_responses
                and outcome.quote_call_attempts == outcome.quote_responses
                and outcome.account_count > 0
                and outcome.eligible_account_count > 0
                and outcome.position_feed_complete
                and outcome.order_feed_complete
                and 1 <= outcome.position_pages <= 3
                and 1 <= outcome.order_pages <= 3
            )
        )
    )


def execute_account_scope_worker_request_from_parent_witness(
    request: AccountScopeWorkerRequest,
    *,
    operation,
    monotonic_ns: Callable[[], int],
    source_root: str,
    runtime_fingerprint: str,
    entry_sha256: str,
    executable_sha256: str,
) -> AccountScopeWorkerReply | None:
    """Claim the account-scope slot through the parent-only witness seam."""
    if (
        type(request) is not AccountScopeWorkerRequest
        or not callable(operation)
        or not callable(monotonic_ns)
        or _remaining(monotonic_ns, request.deadline_monotonic_ns) <= 0
    ):
        return None
    claimed = _claim_pm_account_scope_worker_attempt_from_parent_witness(
        attempt_id=request.attempt_id,
        expected_source_head=request.expected_source_head,
        expected_source_tree=request.expected_source_tree,
        source_certification_run_id=request.source_certification_run_id,
        selected_account_fingerprint=request.selected_account_fingerprint,
        attempt_record_sha256=request.attempt_record_sha256,
    )
    if claimed is None:
        return None
    reservation, claim_digest = claimed
    witness = _AccountScopeWorkerSourceWitness(
        attempt_id=request.attempt_id,
        expected_source_head=request.expected_source_head,
        expected_source_tree=request.expected_source_tree,
        source_certification_run_id=request.source_certification_run_id,
        selected_account_fingerprint=request.selected_account_fingerprint,
        attempt_record_sha256=request.attempt_record_sha256,
        worker_claim_sha256=claim_digest,
        deadline_monotonic_ns=request.deadline_monotonic_ns,
        source_root=source_root,
        runtime_fingerprint=runtime_fingerprint,
        entry_sha256=entry_sha256,
        executable_sha256=executable_sha256,
        parent_source_verified=True,
        _issuer=_WORKER_WITNESS_ISSUER,
    )
    if (
        not _valid_account_scope_worker_source_witness(reservation, witness)
        or _remaining(monotonic_ns, request.deadline_monotonic_ns) <= 0
    ):
        return None
    outcome = operation(reservation, request.deadline_monotonic_ns, witness)
    if (
        type(outcome) is not PMAccountScopeAttemptOutcome
        or _remaining(monotonic_ns, request.deadline_monotonic_ns) <= 0
    ):
        return None
    reply = AccountScopeWorkerReply(
        attempt_id=request.attempt_id,
        expected_source_head=request.expected_source_head,
        expected_source_tree=request.expected_source_tree,
        source_certification_run_id=request.source_certification_run_id,
        selected_account_fingerprint=request.selected_account_fingerprint,
        attempt_record_sha256=request.attempt_record_sha256,
        worker_claim_sha256=claim_digest,
        outcome=outcome,
    )
    encode_account_scope_worker_reply(reply)
    return reply


def _valid_account_scope_worker_source_witness(
    reservation: PMAccountScopeAttemptReservation,
    witness: object,
) -> bool:
    return (
        type(witness) is _AccountScopeWorkerSourceWitness
        and witness._issuer is _WORKER_WITNESS_ISSUER
        and witness.parent_source_verified is True
        and _valid_account_scope_reservation(reservation, verify_source_proof=False)
        and witness.attempt_id == reservation.attempt_id
        and witness.expected_source_head == reservation.expected_source_head
        and witness.expected_source_tree == reservation.expected_source_tree
        and witness.source_certification_run_id
        == reservation.source.source_certification_run_id
        and witness.selected_account_fingerprint
        == reservation.selected_account_fingerprint
        and witness.attempt_record_sha256 == reservation.attempt_record_sha256
        and witness.worker_claim_sha256
        == _pm_account_scope_worker_claim_sha256_from_parent_witness(reservation)
        and type(witness.deadline_monotonic_ns) is int
        and witness.deadline_monotonic_ns > 0
        and type(witness.source_root) is str
        and os.path.normcase(witness.source_root)
        == os.path.normcase(str(reservation.source.repository))
        and type(witness.runtime_fingerprint) is str
        and _SHA256.fullmatch(witness.runtime_fingerprint) is not None
        and type(witness.entry_sha256) is str
        and _SHA256.fullmatch(witness.entry_sha256) is not None
        and type(witness.executable_sha256) is str
        and _SHA256.fullmatch(witness.executable_sha256) is not None
    )


def _validate_account_scope_identity(material: Mapping[str, object]) -> None:
    if (
        type(material.get("attempt_id")) is not str
        or _ATTEMPT_ID.fullmatch(material["attempt_id"]) is None
        or type(material.get("expected_source_head")) is not str
        or _OBJECT_ID.fullmatch(material["expected_source_head"]) is None
        or type(material.get("expected_source_tree")) is not str
        or _OBJECT_ID.fullmatch(material["expected_source_tree"]) is None
        or type(material.get("source_certification_run_id")) is not int
        or material["source_certification_run_id"] <= 0
        or type(material.get("selected_account_fingerprint")) is not str
        or _SHA256.fullmatch(material["selected_account_fingerprint"]) is None
        or type(material.get("attempt_record_sha256")) is not str
        or _SHA256.fullmatch(material["attempt_record_sha256"]) is None
        or type(material.get("deadline_monotonic_ns")) is not int
        or material["deadline_monotonic_ns"] <= 0
    ):
        raise MetadataWorkerProtocolError("account-scope identity rejected")


def _validate_account_scope_reply_identity(material: Mapping[str, object]) -> None:
    _validate_account_scope_identity({**material, "deadline_monotonic_ns": 1})
    if (
        type(material.get("worker_claim_sha256")) is not str
        or _SHA256.fullmatch(material["worker_claim_sha256"]) is None
    ):
        raise MetadataWorkerProtocolError("account-scope reply claim rejected")


def execute_metadata_worker_request(
    request: MetadataWorkerRequest,
    *,
    operation: MetadataWorkerOperation,
    monotonic_ns: Callable[[], int],
) -> MetadataWorkerReply | None:
    """Claim the existing slot, then run only an explicitly injected operation."""
    if (
        type(request) is not MetadataWorkerRequest
        or not callable(operation)
        or not callable(monotonic_ns)
    ):
        raise MetadataWorkerProtocolError("worker dependencies rejected")
    if _remaining(monotonic_ns, request.deadline_monotonic_ns) <= 0:
        return None
    claimed = claim_pm2a_metadata_worker_attempt(
        attempt_id=request.attempt_id,
        expected_source_head=request.expected_source_head,
        expected_source_tree=request.expected_source_tree,
        source_certification_run_id=request.source_certification_run_id,
        attempt_record_sha256=request.attempt_record_sha256,
    )
    if claimed is None:
        return None
    reservation, claim_digest = claimed
    if _remaining(monotonic_ns, request.deadline_monotonic_ns) <= 0:
        return None
    outcome = operation(reservation, request.deadline_monotonic_ns)
    if (
        type(outcome) is not PM2AMetadataAttemptOutcome
        or _remaining(monotonic_ns, request.deadline_monotonic_ns) <= 0
    ):
        return None
    return MetadataWorkerReply(
        attempt_id=request.attempt_id,
        expected_source_head=request.expected_source_head,
        expected_source_tree=request.expected_source_tree,
        source_certification_run_id=request.source_certification_run_id,
        attempt_record_sha256=request.attempt_record_sha256,
        worker_claim_sha256=claim_digest,
        outcome=outcome,
    )


def _execute_metadata_worker_request_from_parent_witness(
    request: MetadataWorkerRequest,
    *,
    operation,
    monotonic_ns: Callable[[], int],
    source_root: str,
    runtime_fingerprint: str,
    entry_sha256: str,
    executable_sha256: str,
) -> MetadataWorkerReply | None:
    """Private bootstrap path; parent owns live Git/GitHub source reproof."""
    if (
        type(request) is not MetadataWorkerRequest
        or not callable(operation)
        or not callable(monotonic_ns)
    ):
        raise MetadataWorkerProtocolError("worker witness dependencies rejected")
    if _remaining(monotonic_ns, request.deadline_monotonic_ns) <= 0:
        return None
    claimed = _claim_pm2a_metadata_worker_attempt_from_parent_witness(
        attempt_id=request.attempt_id,
        expected_source_head=request.expected_source_head,
        expected_source_tree=request.expected_source_tree,
        source_certification_run_id=request.source_certification_run_id,
        attempt_record_sha256=request.attempt_record_sha256,
    )
    if claimed is None:
        return None
    reservation, claim_digest = claimed
    witness = _MetadataWorkerSourceWitness(
        attempt_id=request.attempt_id,
        expected_source_head=request.expected_source_head,
        expected_source_tree=request.expected_source_tree,
        source_certification_run_id=request.source_certification_run_id,
        attempt_record_sha256=request.attempt_record_sha256,
        worker_claim_sha256=claim_digest,
        deadline_monotonic_ns=request.deadline_monotonic_ns,
        loopback_redirect_uri=request.loopback_redirect_uri,
        source_root=source_root,
        runtime_fingerprint=runtime_fingerprint,
        entry_sha256=entry_sha256,
        executable_sha256=executable_sha256,
        parent_source_verified=True,
        _issuer=_WORKER_WITNESS_ISSUER,
    )
    if (
        not _valid_worker_source_witness(reservation, witness)
        or _remaining(monotonic_ns, request.deadline_monotonic_ns) <= 0
    ):
        return None
    outcome = operation(reservation, request.deadline_monotonic_ns, witness)
    if (
        type(outcome) is not PM2AMetadataAttemptOutcome
        or _remaining(monotonic_ns, request.deadline_monotonic_ns) <= 0
    ):
        return None
    return MetadataWorkerReply(
        attempt_id=request.attempt_id,
        expected_source_head=request.expected_source_head,
        expected_source_tree=request.expected_source_tree,
        source_certification_run_id=request.source_certification_run_id,
        attempt_record_sha256=request.attempt_record_sha256,
        worker_claim_sha256=claim_digest,
        outcome=outcome,
    )


def _remaining(monotonic_ns: Callable[[], int], deadline_ns: int) -> int:
    now = monotonic_ns()
    if type(now) is not int:
        return 0
    return deadline_ns - now


def _valid_loopback_redirect_uri(value: object) -> bool:
    if type(value) is not str or len(value) > 2048:
        return False
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme == "http"
        and parsed.hostname == "127.0.0.1"
        and port is not None
        and 1024 <= port <= 65535
        and parsed.username is None
        and parsed.password is None
        and parsed.path == "/robinhood/callback"
        and not parsed.query
        and not parsed.fragment
        and value == f"http://127.0.0.1:{port}/robinhood/callback"
    )


def _validate_reply_identity(reply: MetadataWorkerReply) -> None:
    if (
        type(reply.attempt_id) is not str
        or _ATTEMPT_ID.fullmatch(reply.attempt_id) is None
        or type(reply.expected_source_head) is not str
        or _OBJECT_ID.fullmatch(reply.expected_source_head) is None
        or type(reply.expected_source_tree) is not str
        or _OBJECT_ID.fullmatch(reply.expected_source_tree) is None
        or type(reply.source_certification_run_id) is not int
        or reply.source_certification_run_id <= 0
        or type(reply.attempt_record_sha256) is not str
        or _SHA256.fullmatch(reply.attempt_record_sha256) is None
        or type(reply.worker_claim_sha256) is not str
        or _SHA256.fullmatch(reply.worker_claim_sha256) is None
    ):
        raise MetadataWorkerProtocolError("worker reply identity rejected")


def _safe_reply_outcome(outcome: PM2AMetadataAttemptOutcome) -> bool:
    if (
        type(outcome.source_stable) is not bool
        or type(outcome.provider_attempts_complete) is not bool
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
        or type(outcome.total_deadline_seconds) not in {int, float}
        or type(outcome.per_request_deadline_seconds) not in {int, float}
        or outcome.total_deadline_seconds != 60.0
        or outcome.per_request_deadline_seconds != 10.0
        or type(outcome.tool_classifications) is not tuple
        or any(
            type(item) is not PM2AMetadataToolClassification
            or type(item.tool_name) is not str
            or item.tool_name not in READ_TOOLS
            for item in outcome.tool_classifications
        )
        or (
            outcome.schema_qualification is not None
            and type(outcome.schema_qualification) is not CurrentReadSchemaQualification
        )
    ):
        return False
    return True


def _outcome_material(outcome: PM2AMetadataAttemptOutcome) -> dict[str, object]:
    schema = outcome.schema_qualification
    return {
        "status": outcome.status,
        "reason": outcome.reason,
        "source_stable": outcome.source_stable,
        "oauth_factory_invocation_attempts": outcome.oauth_factory_invocation_attempts,
        "session_context_attempts": outcome.session_context_attempts,
        "session_contexts_opened": outcome.session_contexts_opened,
        "tools_list_call_attempts": outcome.tools_list_call_attempts,
        "tools_list_pages_received": outcome.tools_list_pages_received,
        "total_deadline_seconds": outcome.total_deadline_seconds,
        "per_request_deadline_seconds": outcome.per_request_deadline_seconds,
        "schema_qualification": None if schema is None else _schema_material(schema),
        "tool_classifications": [
            {
                "tool_name": item.tool_name,
                "input_schema_shape": item.input_schema_shape,
                "output_schema_shape": item.output_schema_shape,
                "account_argument_status": item.account_argument_status,
                "account_echo_status": item.account_echo_status,
                "cursor_argument_status": item.cursor_argument_status,
                "cursor_response_status": item.cursor_response_status,
            }
            for item in outcome.tool_classifications
        ],
        "provider_attempts_complete": outcome.provider_attempts_complete,
    }


def _schema_material(schema: CurrentReadSchemaQualification) -> dict[str, object]:
    return {
        "status": schema.status.value,
        "read_tools": [
            {
                "name": fact.name,
                "advertised": fact.advertised,
                "input_schema_sha256": fact.input_schema_sha256,
                "output_schema_sha256": fact.output_schema_sha256,
                "input_arguments_complete": fact.input_arguments_complete,
                "arguments": [
                    {
                        "name": item.name,
                        "required": item.required,
                        "types": None if item.types is None else list(item.types),
                    }
                    for item in fact.arguments
                ],
                "account_argument_status": fact.account_argument_status.value,
                "pagination_arguments": list(fact.pagination_arguments),
                "order_filter_arguments": list(fact.order_filter_arguments),
                "result_schema_shape_complete": fact.result_schema_shape_complete,
                "result_account_binding_paths": (
                    None
                    if fact.result_account_binding_paths is None
                    else list(fact.result_account_binding_paths)
                ),
                "result_pagination_paths": (
                    None
                    if fact.result_pagination_paths is None
                    else list(fact.result_pagination_paths)
                ),
            }
            for fact in schema.read_tools
        ],
        "tools_list_pages": schema.tools_list_pages,
        "pagination_complete": schema.pagination_complete,
        "quarantined_tool_count": schema.quarantined_tool_count,
        "order_scope": schema.order_scope.value,
    }


def _outcome_from_material(material: object) -> PM2AMetadataAttemptOutcome:
    expected = {
        "status",
        "reason",
        "source_stable",
        "oauth_factory_invocation_attempts",
        "session_context_attempts",
        "session_contexts_opened",
        "tools_list_call_attempts",
        "tools_list_pages_received",
        "total_deadline_seconds",
        "per_request_deadline_seconds",
        "schema_qualification",
        "tool_classifications",
        "provider_attempts_complete",
    }
    if type(material) is not dict or set(material) != expected:
        raise ValueError("outcome shape rejected")
    classifications_raw = material["tool_classifications"]
    if type(classifications_raw) is not list:
        raise ValueError("classification shape rejected")
    classifications: list[PM2AMetadataToolClassification] = []
    for item in classifications_raw:
        item_expected = {
            "tool_name",
            "input_schema_shape",
            "output_schema_shape",
            "account_argument_status",
            "account_echo_status",
            "cursor_argument_status",
            "cursor_response_status",
        }
        if type(item) is not dict or set(item) != item_expected:
            raise ValueError("classification fields rejected")
        classifications.append(PM2AMetadataToolClassification(**item))
    schema_raw = material["schema_qualification"]
    schema = None if schema_raw is None else _schema_from_material(schema_raw)
    return PM2AMetadataAttemptOutcome(
        status=material["status"],
        reason=material["reason"],
        source_stable=material["source_stable"],
        oauth_factory_invocation_attempts=material["oauth_factory_invocation_attempts"],
        session_context_attempts=material["session_context_attempts"],
        session_contexts_opened=material["session_contexts_opened"],
        tools_list_call_attempts=material["tools_list_call_attempts"],
        tools_list_pages_received=material["tools_list_pages_received"],
        total_deadline_seconds=material["total_deadline_seconds"],
        per_request_deadline_seconds=material["per_request_deadline_seconds"],
        schema_qualification=schema,
        tool_classifications=tuple(classifications),
        provider_attempts_complete=material["provider_attempts_complete"],
    )


def _schema_from_material(material: object) -> CurrentReadSchemaQualification:
    expected = {
        "status",
        "read_tools",
        "tools_list_pages",
        "pagination_complete",
        "quarantined_tool_count",
        "order_scope",
    }
    if type(material) is not dict or set(material) != expected:
        raise ValueError("schema shape rejected")
    facts_raw = material["read_tools"]
    if type(facts_raw) is not list:
        raise ValueError("schema fact list rejected")
    facts: list[ReadToolSchemaFact] = []
    for item in facts_raw:
        fact_fields = {
            "name",
            "advertised",
            "input_schema_sha256",
            "output_schema_sha256",
            "input_arguments_complete",
            "arguments",
            "account_argument_status",
            "pagination_arguments",
            "order_filter_arguments",
            "result_schema_shape_complete",
            "result_account_binding_paths",
            "result_pagination_paths",
        }
        if type(item) is not dict or set(item) != fact_fields:
            raise ValueError("schema fact fields rejected")
        arguments_raw = item["arguments"]
        if type(arguments_raw) is not list:
            raise ValueError("argument list rejected")
        arguments: list[ArgumentSchemaFact] = []
        for argument in arguments_raw:
            if type(argument) is not dict or set(argument) != {
                "name",
                "required",
                "types",
            }:
                raise ValueError("argument fields rejected")
            types = argument["types"]
            if types is not None and type(types) is not list:
                raise ValueError("argument type list rejected")
            arguments.append(
                ArgumentSchemaFact(
                    name=argument["name"],
                    required=argument["required"],
                    types=None if types is None else tuple(types),
                )
            )
        facts.append(
            ReadToolSchemaFact(
                name=item["name"],
                advertised=item["advertised"],
                input_schema_sha256=item["input_schema_sha256"],
                output_schema_sha256=item["output_schema_sha256"],
                input_arguments_complete=item["input_arguments_complete"],
                arguments=tuple(arguments),
                account_argument_status=SchemaFieldStatus(
                    item["account_argument_status"]
                ),
                pagination_arguments=tuple(item["pagination_arguments"]),
                order_filter_arguments=tuple(item["order_filter_arguments"]),
                result_schema_shape_complete=item["result_schema_shape_complete"],
                result_account_binding_paths=(
                    None
                    if item["result_account_binding_paths"] is None
                    else tuple(item["result_account_binding_paths"])
                ),
                result_pagination_paths=(
                    None
                    if item["result_pagination_paths"] is None
                    else tuple(item["result_pagination_paths"])
                ),
            )
        )
    return CurrentReadSchemaQualification(
        status=SchemaQualificationStatus(material["status"]),
        read_tools=tuple(facts),
        tools_list_pages=material["tools_list_pages"],
        pagination_complete=material["pagination_complete"],
        quarantined_tool_count=material["quarantined_tool_count"],
        order_scope=OrderScopeQualification(material["order_scope"]),
    )


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant: {value}")
