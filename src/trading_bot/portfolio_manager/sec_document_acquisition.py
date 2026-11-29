"""Bounded two-document SEC acquisition plan and fake-only harness.

The acquisition path selects an exact accession-index row for the original
filing and a distinct SEC-generated extracted XBRL instance. It never treats
the generated instance as an original filer-submitted EX-101.INS artifact.
The manually invoked real transport boundary lives in
``sec_document_real.py`` and is intentionally not imported here.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import stat
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from html.parser import HTMLParser
from pathlib import Path
from typing import Protocol, runtime_checkable
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid5

from trading_bot.domain._validation import normalize_utc
from trading_bot.portfolio_manager.sec_native_observation import (
    SECObservationError,
    SECSourceAdmission,
    load_sec_source_admission_record,
    sec_source_is_currently_admitted,
)

_GIT_ID = re.compile(r"^[0-9a-f]{40}$")
_CIK = re.compile(r"^[0-9]{10}$")
_ACCESSION = re.compile(r"^[0-9]{10}-[0-9]{2}-[0-9]{6}$")
_SEQUENCE = re.compile(r"^[0-9]{1,6}$")
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$")
_SAFE_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,159}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_ATTEMPT_NAMESPACE = UUID("fa6eaa8c-5223-59a4-bde7-754244028ff0")
_AUTHORIZATION_SCHEMA = "arch152-pm2d-b1-a-sec-document-effect-authorization/v1"
_PLAN_SCHEMA = "arch152-pm2d-b1-a-sec-document-acquisition-plan/v1"
_RESULT_SCHEMA = "arch152-pm2d-b1-a-sec-document-acquisition/v1"
_MANIFEST_SCHEMA = "arch152-pm2d-b1-a-sec-document-manifest-verification/v1"
_ATTEMPT_DIRECTORY = "pm2d-b1-a-sec-documents"
_EVIDENCE_BASE = Path(r"F:\AI\temp")
_EVIDENCE_ROOT = _EVIDENCE_BASE / _ATTEMPT_DIRECTORY
_EXPECTED_WORKTREE = Path(r"F:\AI\worktrees\ai-trading-bot-portfolio-manager-current")
_EXPECTED_BRANCH = "feature/robinhood-portfolio-manager-current"
_EXPECTED_ORIGIN = "https://github.com/callmedraken/ai-trading-bot.git"
_MAX_INDEX_BYTES = 1_000_000
_MAX_INSTANCE_BYTES = 5_000_000
_MAX_TOTAL_RESPONSE_BYTES = _MAX_INDEX_BYTES + _MAX_INSTANCE_BYTES
_REQUEST_TIMEOUT_SECONDS = 10
_TOTAL_TIME_LIMIT_SECONDS = 30
_MAX_AUTHORITY_RECORD_BYTES = 128_000
_USER_AGENT_MAX = 200


class SECDocumentAcquisitionError(ValueError):
    """A fixed plan, manifest, transport-response, or custody failure."""


class SECDocumentAcquisitionOutcome(StrEnum):
    SOURCE_ADMISSION_FAILED = "SOURCE_ADMISSION_FAILED"
    EFFECT_AUTHORIZATION_FAILED = "EFFECT_AUTHORIZATION_FAILED"
    ATTEMPT_CONSUMED = "ATTEMPT_CONSUMED"
    EVIDENCE_WRITE_FAILED = "EVIDENCE_WRITE_FAILED"
    PROVIDER_FAILED = "PROVIDER_FAILED"
    INDEX_REJECTED = "INDEX_REJECTED"
    MANIFEST_REJECTED = "MANIFEST_REJECTED"
    INSTANCE_REJECTED = "INSTANCE_REJECTED"
    DOCUMENTS_ACQUIRED_FOR_REVIEW = "DOCUMENTS_ACQUIRED_FOR_REVIEW"


@dataclass(frozen=True, slots=True)
class SECDocumentAcquisitionPlan:
    """Exact two-GET plan for one original filing and generated XML instance."""

    expected_source_head: str
    expected_source_tree: str
    issuer_cik: str
    accession: str
    filing_form: str
    filing_date: date
    period_end: date
    index_url: str
    original_document_name: str
    original_document_sequence: str
    original_document_type: str
    original_document_description: str
    original_document_url: str
    instance_document_name: str
    instance_document_sequence: str
    instance_document_type: str
    instance_document_description: str
    instance_document_url: str
    instance_document_size_bytes: int
    user_agent: str
    attempt_id: UUID | None = None
    evidence_root: str = str(_EVIDENCE_ROOT)
    max_index_bytes: int = _MAX_INDEX_BYTES
    max_instance_bytes: int = _MAX_INSTANCE_BYTES
    request_timeout_seconds: int = _REQUEST_TIMEOUT_SECONDS
    total_time_limit_seconds: int = _TOTAL_TIME_LIMIT_SECONDS
    automatic_retry: bool = False

    def __post_init__(self) -> None:
        for name in ("expected_source_head", "expected_source_tree"):
            value = getattr(self, name)
            if not isinstance(value, str) or not _GIT_ID.fullmatch(value):
                raise ValueError(f"{name} must be a lowercase 40-character Git ID")
        if not isinstance(self.issuer_cik, str) or not _CIK.fullmatch(self.issuer_cik):
            raise ValueError("issuer_cik must be an exact ten-digit CIK")
        if not isinstance(self.accession, str) or not _ACCESSION.fullmatch(
            self.accession
        ):
            raise ValueError("accession must be an exact dashed EDGAR accession")
        if self.filing_form not in {"10-K", "10-Q"}:
            raise ValueError("the selected source must be one original 10-K or 10-Q")
        if type(self.filing_date) is not date or type(self.period_end) is not date:
            raise TypeError("filing_date and period_end must be dates")
        for name in ("original_document_name", "instance_document_name"):
            value = getattr(self, name)
            if not isinstance(value, str) or not _SAFE_NAME.fullmatch(value):
                raise ValueError(f"{name} must be one safe exact archive filename")
        if not self.original_document_name.lower().endswith((".htm", ".html")):
            raise ValueError("the original inline filing document must be HTML")
        if not self.instance_document_name.lower().endswith("_htm.xml"):
            raise ValueError("the generated XBRL instance name must end in _htm.xml")
        if not isinstance(
            self.original_document_sequence, str
        ) or not _SEQUENCE.fullmatch(self.original_document_sequence):
            raise ValueError("original_document_sequence must be an exact sequence")
        if not isinstance(
            self.instance_document_sequence, str
        ) or not _SEQUENCE.fullmatch(self.instance_document_sequence):
            raise ValueError("instance_document_sequence must be an exact sequence")
        if (
            self.original_document_type != self.filing_form
            or self.original_document_description.strip().upper()
            not in {
                self.filing_form,
                f"FORM {self.filing_form}",
            }
        ):
            raise ValueError(
                "the exact original document row must match the selected form"
            )
        if (
            self.instance_document_type != "XML"
            or self.instance_document_description.strip().upper()
            != "EXTRACTED XBRL INSTANCE DOCUMENT"
        ):
            raise ValueError(
                "the generated instance row type and description are exact"
            )
        if (
            type(self.max_index_bytes) is not int
            or not 1 <= self.max_index_bytes <= _MAX_INDEX_BYTES
            or type(self.max_instance_bytes) is not int
            or not 1 <= self.max_instance_bytes <= _MAX_INSTANCE_BYTES
            or type(self.request_timeout_seconds) is not int
            or not 1 <= self.request_timeout_seconds <= _REQUEST_TIMEOUT_SECONDS
            or type(self.total_time_limit_seconds) is not int
            or not 1 <= self.total_time_limit_seconds <= _TOTAL_TIME_LIMIT_SECONDS
            or self.automatic_retry is not False
        ):
            raise ValueError("request, byte, and retry bounds are fixed and finite")
        if (
            type(self.instance_document_size_bytes) is not int
            or not 1 <= self.instance_document_size_bytes <= self.max_instance_bytes
        ):
            raise ValueError("the indexed generated-instance size is outside the bound")
        if (
            not isinstance(self.user_agent, str)
            or "@" not in self.user_agent
            or "\r" in self.user_agent
            or "\n" in self.user_agent
            or len(self.user_agent) > _USER_AGENT_MAX
        ):
            raise ValueError("a bounded SEC User-Agent with contact email is required")
        if self.evidence_root != str(_EVIDENCE_ROOT):
            raise ValueError("the plan must bind the canonical external evidence root")
        expected_directory = str(int(self.issuer_cik))
        accession_path = self.accession.replace("-", "")
        expected_prefix = f"/Archives/edgar/data/{expected_directory}/{accession_path}/"
        expected_index = (
            f"https://www.sec.gov{expected_prefix}{self.accession}-index.htm"
        )
        if self.index_url != expected_index:
            raise ValueError("index_url must be the exact canonical accession index")
        if self.original_document_url != (
            f"https://www.sec.gov{expected_prefix}{self.original_document_name}"
        ):
            raise ValueError("original_document_url must be its direct archive member")
        if self.instance_document_url != (
            f"https://www.sec.gov{expected_prefix}{self.instance_document_name}"
        ):
            raise ValueError("instance_document_url must be its direct archive member")
        if self.attempt_id is not None and not isinstance(self.attempt_id, UUID):
            raise TypeError("attempt_id must be UUID when provided")
        canonical_attempt = canonical_sec_document_attempt_id(self)
        if self.attempt_id is None:
            object.__setattr__(self, "attempt_id", canonical_attempt)
        elif self.attempt_id != canonical_attempt:
            raise ValueError("attempt_id is not canonical for this document plan")

    @property
    def plan_id(self) -> str:
        return hashlib.sha256(_canonical_json_bytes(self._manifest_core())).hexdigest()

    @property
    def requested_endpoints(self) -> tuple[str, str]:
        return (self.index_url, self.instance_document_url)

    def source_matches(self, head: str, tree: str) -> bool:
        return head == self.expected_source_head and tree == self.expected_source_tree

    def to_manifest(self) -> dict[str, object]:
        manifest = self._manifest_core()
        manifest["plan_id"] = self.plan_id
        return manifest

    def _manifest_core(self) -> dict[str, object]:
        return {
            "schema": _PLAN_SCHEMA,
            "attempt_id": str(self.attempt_id),
            "expected_source_head": self.expected_source_head,
            "expected_source_tree": self.expected_source_tree,
            "issuer_cik": self.issuer_cik,
            "accession": self.accession,
            "filing_form": self.filing_form,
            "filing_date": self.filing_date.isoformat(),
            "period_end": self.period_end.isoformat(),
            "index_url": self.index_url,
            "index_document_name": self.index_url.rsplit("/", 1)[-1],
            "original_document": {
                "name": self.original_document_name,
                "sequence": self.original_document_sequence,
                "type": self.original_document_type,
                "description": self.original_document_description,
                "url": self.original_document_url,
                "provenance": "ORIGINAL_FILER_SUBMITTED_INLINE_XBRL_DOCUMENT",
            },
            "generated_instance": {
                "name": self.instance_document_name,
                "sequence": self.instance_document_sequence,
                "type": self.instance_document_type,
                "description": self.instance_document_description,
                "url": self.instance_document_url,
                "size_bytes_from_index": self.instance_document_size_bytes,
                "artifact_kind": "SEC_GENERATED_EXTRACTED_XBRL_INSTANCE",
                "provenance": "SEC_GENERATED_EXTRACTED_INSTANCE_NOT_ORIGINAL_EX101_INS",
            },
            "request_method": "GET",
            "request_count": 2,
            "max_request_attempts_per_endpoint": 1,
            "max_response_bytes": {
                "index": self.max_index_bytes,
                "instance": self.max_instance_bytes,
                "total": self.max_total_response_bytes,
            },
            "request_timeout_seconds": self.request_timeout_seconds,
            "total_time_limit_seconds": self.total_time_limit_seconds,
            "automatic_retry": False,
            "accept_headers": {"index": "text/html", "instance": "application/xml"},
            "accept_encoding": "identity",
            "user_agent": self.user_agent,
            "user_agent_sha256": hashlib.sha256(
                self.user_agent.encode("utf-8")
            ).hexdigest(),
            "evidence_root": self.evidence_root,
        }

    @property
    def max_total_response_bytes(self) -> int:
        return self.max_index_bytes + self.max_instance_bytes


def canonical_sec_document_attempt_id(plan: SECDocumentAcquisitionPlan) -> UUID:
    """Stable UUID5 over source and exact document identity, excluding custody path."""

    material = {
        "schema": "arch152-pm2d-b1-a-sec-document-attempt/v1",
        "source_head": plan.expected_source_head,
        "source_tree": plan.expected_source_tree,
        "issuer_cik": plan.issuer_cik,
        "accession": plan.accession,
        "filing_form": plan.filing_form,
        "filing_date": plan.filing_date.isoformat(),
        "period_end": plan.period_end.isoformat(),
        "index_url": plan.index_url,
        "original_document_name": plan.original_document_name,
        "original_document_sequence": plan.original_document_sequence,
        "original_document_type": plan.original_document_type,
        "original_document_description": plan.original_document_description,
        "original_document_url": plan.original_document_url,
        "instance_document_name": plan.instance_document_name,
        "instance_document_sequence": plan.instance_document_sequence,
        "instance_document_type": plan.instance_document_type,
        "instance_document_description": plan.instance_document_description,
        "instance_document_size_bytes": plan.instance_document_size_bytes,
        "instance_document_url": plan.instance_document_url,
        "artifact_kind": "SEC_GENERATED_EXTRACTED_XBRL_INSTANCE",
    }
    return uuid5(_ATTEMPT_NAMESPACE, _canonical_json_bytes(material).decode("utf-8"))


@dataclass(frozen=True, slots=True)
class SECDocumentAuthorization:
    """Two-request B1-A grant; it never changes B1-R's one-request grant."""

    authorization_id: str
    approved_plan_id: str
    approved_source_head: str
    approved_source_tree: str
    approved_attempt_id: UUID
    source_admission_sha256: str
    reviewed_by: str
    issued_at: datetime
    expires_at: datetime
    review_record_sha256: str
    authorization_record_path: str | None = None
    authorization_record_bytes: bytes | None = field(default=None, repr=False)
    max_requests: int = 2
    max_requests_per_endpoint: int = 1
    automatic_retry: bool = False

    def __post_init__(self) -> None:
        if not _SAFE_TOKEN.fullmatch(self.authorization_id):
            raise ValueError("authorization_id must be a safe opaque identifier")
        for name in (
            "approved_plan_id",
            "source_admission_sha256",
            "review_record_sha256",
        ):
            if not _SHA256.fullmatch(getattr(self, name)):
                raise ValueError(f"{name} must be a lowercase SHA-256 digest")
        for name in ("approved_source_head", "approved_source_tree"):
            if not _GIT_ID.fullmatch(getattr(self, name)):
                raise ValueError(f"{name} must be a lowercase Git ID")
        if not isinstance(self.approved_attempt_id, UUID):
            raise TypeError("approved_attempt_id must be UUID")
        if not _SAFE_TOKEN.fullmatch(self.reviewed_by):
            raise ValueError("reviewed_by must be a safe reviewer identifier")
        issued = normalize_utc(self.issued_at, "authorization issued_at")
        expires = normalize_utc(self.expires_at, "authorization expires_at")
        if expires <= issued or expires - issued > timedelta(hours=1):
            raise ValueError(
                "authorization window must be positive and at most one hour"
            )
        object.__setattr__(self, "issued_at", issued)
        object.__setattr__(self, "expires_at", expires)
        if (
            self.max_requests != 2
            or self.max_requests_per_endpoint != 1
            or self.automatic_retry is not False
        ):
            raise ValueError("B1-A authorization permits exactly two one-shot requests")
        if self.authorization_record_path is not None and not isinstance(
            self.authorization_record_path, str
        ):
            raise TypeError("authorization_record_path must be text")
        if self.authorization_record_bytes is not None and (
            not isinstance(self.authorization_record_bytes, bytes)
            or hashlib.sha256(self.authorization_record_bytes).hexdigest()
            != self.review_record_sha256
        ):
            raise ValueError("authorization bytes do not match their digest")

    def matches(
        self,
        plan: SECDocumentAcquisitionPlan,
        admission: SECSourceAdmission,
        now: datetime,
    ) -> bool:
        current = normalize_utc(now, "authorization check time")
        return (
            self.approved_plan_id == plan.plan_id
            and self.approved_source_head == plan.expected_source_head
            and self.approved_source_tree == plan.expected_source_tree
            and self.approved_attempt_id == plan.attempt_id
            and self.source_admission_sha256 == admission.evidence_sha256
            and self.issued_at <= current <= self.expires_at
        )


class SECRequestStatus(StrEnum):
    NOT_DISPATCHED = "NOT_DISPATCHED"
    PROVIDER_FAILED = "PROVIDER_FAILED"
    RESPONSE_REJECTED = "RESPONSE_REJECTED"
    MANIFEST_VERIFIED = "MANIFEST_VERIFIED"
    DOCUMENT_STORED = "DOCUMENT_STORED"


@dataclass(frozen=True, slots=True)
class SECDocumentAcquisitionCounters:
    provider_invocations: int = 0
    request_intents: int = 0
    response_documents: int = 0
    response_bytes: int = 0
    response_bytes_received: int | None = 0
    credential_reads: int = 0
    account_reads: int = 0
    ai_calls: int = 0
    broker_effects: int = 0
    production_mutations: int = 0
    source_facts_created: int = 0


@dataclass(frozen=True, slots=True)
class SECDocumentRequestArtifacts:
    ordinal: int
    label: str
    intent_path: str
    raw_path: str
    receipt_path: str
    terminal_path: str
    response_sha256: str | None = None
    response_length: int | None = None
    received_at: datetime | None = None
    complete: bool = False


@dataclass(frozen=True, slots=True)
class SECDocumentAcquisitionResult:
    outcome: SECDocumentAcquisitionOutcome
    reason_code: str
    mode: str
    plan_id: str
    attempt_id: UUID
    expected_source_head: str
    expected_source_tree: str
    issuer_cik: str
    accession: str
    filing_form: str
    index_url: str
    original_document_name: str
    original_document_sequence: str
    original_document_type: str
    original_document_url: str
    instance_document_name: str
    instance_document_sequence: str
    instance_document_type: str
    instance_document_url: str
    instance_artifact_kind: str
    evidence_root: str
    attempt_root: str
    manifest_verification_sha256: str | None
    requests: tuple[SECDocumentRequestArtifacts, ...]
    counters: SECDocumentAcquisitionCounters
    source_fact_created: bool = False
    public_availability_witness: str = "UNPROVEN"
    security_identity_witness: str = "UNPROVEN"


@dataclass(frozen=True, slots=True)
class SECDocumentTransportResponse:
    status_code: int
    content_type: str
    content_encoding: str
    body: bytes
    final_url: str
    received_at: datetime
    declared_content_length: str | None = None
    body_complete: bool = True

    def __post_init__(self) -> None:
        if type(self.status_code) is not int or not 100 <= self.status_code <= 599:
            raise ValueError("HTTP status must be an integer response code")
        if not isinstance(self.content_type, str) or not isinstance(
            self.content_encoding, str
        ):
            raise TypeError("response content headers must be text")
        if type(self.body) is not bytes:
            raise TypeError("response body must be exact bytes")
        if not isinstance(self.final_url, str):
            raise TypeError("final_url must be text")
        object.__setattr__(
            self,
            "received_at",
            normalize_utc(self.received_at, "response receipt time"),
        )
        if self.declared_content_length is not None and not isinstance(
            self.declared_content_length, str
        ):
            raise TypeError("declared_content_length must be text when present")
        if type(self.body_complete) is not bool:
            raise TypeError("body_complete must be boolean")


class SECDocumentTransportFailure(SECObservationError):
    """Fixed provider failure with any transport-observed partial bytes."""

    def __init__(
        self,
        reason_code: str,
        *,
        partial_body: bytes = b"",
        response_bytes_received: int | None = None,
        response_metadata: Mapping[str, object] | None = None,
    ) -> None:
        self.reason_code = reason_code
        self.partial_body = partial_body
        self.response_bytes_received = response_bytes_received
        self.response_metadata = dict(response_metadata or {})
        super().__init__(reason_code)


def _response_socket(response: http.client.HTTPResponse):
    """Find the socket that backs the actual HTTP response body stream."""

    stream = getattr(response, "fp", None)
    raw = getattr(stream, "raw", None)
    sock = getattr(raw, "_sock", None)
    if sock is None:
        nested = getattr(stream, "fp", None)
        raw = getattr(nested, "raw", None)
        sock = getattr(raw, "_sock", None)
    if sock is None:
        raise SECDocumentTransportFailure(
            "BOUNDED_RESPONSE_SOCKET_UNAVAILABLE",
            response_bytes_received=0,
        )
    return sock


def read_bounded_sec_document_response_body(
    response: http.client.HTTPResponse,
    *,
    timeout_seconds: int,
    deadline: float,
    max_bytes: int,
    declared_content_length: int | None,
    response_metadata: Mapping[str, object],
    read_chunk_size: int = 64 * 1024,
) -> bytes:
    """Read one already-open SEC response with bounded socket operations.

    This helper only consumes an HTTPResponse supplied by its caller. It does
    not open a connection and is shared with inert socket-pair regression tests.
    For each read, a typed timeout is attributed to the constraint selected
    before blocking or to the total deadline if that deadline has expired when
    the timeout is handled. Equal operation and total limits select the total
    deadline.
    """

    if read_chunk_size <= 0:
        raise ValueError("read_chunk_size must be positive")
    if declared_content_length is not None and declared_content_length > max_bytes:
        raise SECDocumentTransportFailure(
            "CONTENT_LENGTH_EXCEEDS_PLAN_BOUND",
            response_bytes_received=0,
            response_metadata=response_metadata,
        )
    body = bytearray()
    response_socket = None
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SECDocumentTransportFailure(
                "TOTAL_TIME_LIMIT_REACHED_DURING_BODY_READ",
                partial_body=bytes(body),
                response_bytes_received=len(body),
                response_metadata=response_metadata,
            )
        if declared_content_length is not None and response.length == 0:
            if len(body) != declared_content_length:
                raise SECDocumentTransportFailure(
                    "CONTENT_LENGTH_MISMATCH",
                    partial_body=bytes(body),
                    response_bytes_received=len(body),
                    response_metadata=response_metadata,
                )
            return bytes(body)
        if response.isclosed():
            raise SECDocumentTransportFailure(
                "HTTP_RESPONSE_CLOSED_BEFORE_BODY_COMPLETION",
                partial_body=bytes(body),
                response_bytes_received=len(body),
                response_metadata=response_metadata,
            )
        if response_socket is None:
            response_socket = _response_socket(response)
        deadline_limited = remaining <= timeout_seconds
        operation_timeout = min(timeout_seconds, remaining)
        try:
            response_socket.settimeout(operation_timeout)
        except (OSError, TimeoutError) as error:
            reason = (
                "TOTAL_TIME_LIMIT_REACHED_DURING_BODY_READ"
                if time.monotonic() >= deadline
                else "SOCKET_READ_FAILED"
            )
            raise SECDocumentTransportFailure(
                reason,
                partial_body=bytes(body),
                response_bytes_received=len(body),
                response_metadata=response_metadata,
            ) from error
        try:
            chunk = response.read(min(read_chunk_size, max_bytes + 1 - len(body)))
        except (OSError, TimeoutError, http.client.HTTPException) as error:
            partial = getattr(error, "partial", b"")
            if isinstance(partial, bytes):
                body.extend(partial)
            if isinstance(error, TimeoutError):
                deadline_expired_while_handling = time.monotonic() >= deadline
                reason = (
                    "TOTAL_TIME_LIMIT_REACHED_DURING_BODY_READ"
                    if deadline_limited or deadline_expired_while_handling
                    else "SOCKET_READ_TIMEOUT"
                )
            else:
                reason = "SOCKET_READ_FAILED"
            raise SECDocumentTransportFailure(
                reason,
                partial_body=bytes(body),
                response_bytes_received=len(body),
                response_metadata=response_metadata,
            ) from error
        body.extend(chunk)
        if len(body) > max_bytes:
            raise SECDocumentTransportFailure(
                "RESPONSE_BYTES_EXCEED_PLAN_BOUND",
                partial_body=bytes(body),
                response_bytes_received=len(body),
                response_metadata=response_metadata,
            )
        if declared_content_length is not None and len(body) > declared_content_length:
            raise SECDocumentTransportFailure(
                "CONTENT_LENGTH_EXCEEDED",
                partial_body=bytes(body),
                response_bytes_received=len(body),
                response_metadata=response_metadata,
            )
        if time.monotonic() >= deadline:
            raise SECDocumentTransportFailure(
                "TOTAL_TIME_LIMIT_REACHED_DURING_BODY_READ",
                partial_body=bytes(body),
                response_bytes_received=len(body),
                response_metadata=response_metadata,
            )
        if not chunk:
            if declared_content_length is not None:
                raise SECDocumentTransportFailure(
                    "CONTENT_LENGTH_MISMATCH",
                    partial_body=bytes(body),
                    response_bytes_received=len(body),
                    response_metadata=response_metadata,
                )
            if response.isclosed():
                return bytes(body)
            raise SECDocumentTransportFailure(
                "HTTP_RESPONSE_EOF_BEFORE_COMPLETION",
                partial_body=bytes(body),
                response_bytes_received=len(body),
                response_metadata=response_metadata,
            )
        if declared_content_length is not None and response.length == 0:
            if len(body) != declared_content_length:
                raise SECDocumentTransportFailure(
                    "CONTENT_LENGTH_MISMATCH",
                    partial_body=bytes(body),
                    response_bytes_received=len(body),
                    response_metadata=response_metadata,
                )
            return bytes(body)
        if declared_content_length is None and response.isclosed():
            return bytes(body)


@runtime_checkable
class SECDocumentTransport(Protocol):
    def get(
        self,
        url: str,
        *,
        user_agent: str,
        accept_header: str,
        timeout_seconds: int,
        total_time_limit_seconds: float,
        max_bytes: int,
    ) -> SECDocumentTransportResponse: ...


class SECInertDocumentFakeTransport:
    """Exact deterministic fake; it has no callback or network capability."""

    def __init__(
        self,
        plan: SECDocumentAcquisitionPlan,
        responses: tuple[
            SECDocumentTransportResponse | SECDocumentTransportFailure, ...
        ],
    ) -> None:
        if type(plan) is not SECDocumentAcquisitionPlan:
            raise TypeError("the exact document plan is required")
        if type(responses) is not tuple or len(responses) not in {1, 2}:
            raise ValueError("the fake must contain one or two preloaded responses")
        if any(
            type(response)
            not in {SECDocumentTransportResponse, SECDocumentTransportFailure}
            for response in responses
        ):
            raise TypeError("fake responses must be immutable response/error records")
        self._plan = plan
        self._endpoints = plan.requested_endpoints
        self._responses = responses
        self._calls: list[dict[str, object]] = []

    @property
    def calls(self) -> tuple[dict[str, object], ...]:
        return tuple(dict(call) for call in self._calls)

    def get(
        self,
        url: str,
        *,
        user_agent: str,
        accept_header: str,
        timeout_seconds: int,
        total_time_limit_seconds: float,
        max_bytes: int,
    ) -> SECDocumentTransportResponse:
        ordinal = len(self._calls)
        if ordinal >= len(self._responses) or url != self._endpoints[ordinal]:
            raise SECDocumentTransportFailure("FAKE_REQUEST_OUTSIDE_PRELOADED_PLAN")
        expected = (
            (
                "text/html",
                self._plan.request_timeout_seconds,
                self._plan.max_index_bytes,
            ),
            (
                "application/xml",
                self._plan.request_timeout_seconds,
                self._plan.max_instance_bytes,
            ),
        )[ordinal]
        if (
            user_agent != self._plan.user_agent
            or accept_header != expected[0]
            or timeout_seconds != expected[1]
            or not 0 < total_time_limit_seconds <= self._plan.total_time_limit_seconds
            or max_bytes != expected[2]
        ):
            raise SECDocumentTransportFailure("FAKE_REQUEST_OUTSIDE_PLAN_BOUNDS")
        self._calls.append(
            {
                "url": url,
                "user_agent": user_agent,
                "accept_header": accept_header,
                "timeout_seconds": timeout_seconds,
                "total_time_limit_seconds": total_time_limit_seconds,
                "max_bytes": max_bytes,
            }
        )
        response = self._responses[ordinal]
        if type(response) is SECDocumentTransportFailure:
            raise response
        return response


@dataclass(frozen=True, slots=True)
class _IndexRow:
    sequence: str
    description: str
    document_name: str
    document_type: str
    size_bytes: int
    href: str


class _IndexTableParser(HTMLParser):
    """Read only SEC filing-index document rows from its two named tables."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._table: str | None = None
        self._row: dict[str, object] | None = None
        self._cell: list[str] | None = None
        self._anchor_href: str | None = None
        self._anchor_text: list[str] | None = None
        self.tables: dict[str, list[_IndexRow]] = {
            "DOCUMENT FORMAT FILES": [],
            "DATA FILES": [],
        }
        self.table_counts: dict[str, int] = {
            "DOCUMENT FORMAT FILES": 0,
            "DATA FILES": 0,
        }

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag.lower() == "table":
            summary = (values.get("summary") or "").strip().upper()
            if summary in self.tables:
                self.table_counts[summary] += 1
                self._table = summary
        elif self._table is not None and tag.lower() == "tr":
            self._row = {"cells": [], "hrefs": []}
        elif self._row is not None and tag.lower() in {"td", "th"}:
            self._cell = []
        elif self._cell is not None and tag.lower() == "a":
            self._anchor_href = values.get("href")
            self._anchor_text = []

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)
        if self._anchor_text is not None:
            self._anchor_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        lowered = tag.lower()
        if lowered == "a" and self._row is not None and self._anchor_text is not None:
            hrefs = self._row["hrefs"]
            assert isinstance(hrefs, list)
            hrefs.append(
                (self._anchor_href, " ".join("".join(self._anchor_text).split()))
            )
            self._anchor_href = None
            self._anchor_text = None
        elif lowered in {"td", "th"} and self._row is not None:
            cells = self._row["cells"]
            assert isinstance(cells, list)
            cells.append(" ".join("".join(self._cell or []).split()))
            self._cell = None
        elif lowered == "tr" and self._table is not None and self._row is not None:
            self._commit_row()
            self._row = None
        elif lowered == "table" and self._table is not None:
            self._table = None

    def _commit_row(self) -> None:
        assert self._table is not None and self._row is not None
        cells = self._row["cells"]
        hrefs = self._row["hrefs"]
        assert isinstance(cells, list) and isinstance(hrefs, list)
        if len(cells) != 5 or not str(cells[0]).isdigit():
            return
        try:
            size = int(str(cells[4]).replace(",", ""))
        except ValueError:
            return
        if size < 0:
            return
        link = next(
            (
                (href, text)
                for href, text in hrefs
                if isinstance(href, str) and href and isinstance(text, str)
            ),
            None,
        )
        if link is None:
            return
        href, anchor_text = link
        name = anchor_text.strip() or str(cells[2]).strip()
        self.tables[self._table].append(
            _IndexRow(
                sequence=str(cells[0]).strip(),
                description=str(cells[1]).strip(),
                document_name=name,
                document_type=str(cells[3]).strip(),
                size_bytes=size,
                href=href,
            )
        )


class _IndexMetadataParser(HTMLParser):
    """Read form and filer identity from SEC header structures, not URLs."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._capture: str | None = None
        self._parts: list[str] = []
        self._pending_label: str | None = None
        self._form_header_capture = False
        self._form_header_parts: list[str] = []
        self._company_name_capture = False
        self._cik_marker_pending = False
        self._cik_link_capture = False
        self._cik_link_parts: list[str] = []
        self.form_headers: list[str] = []
        self.filer_ciks: list[str] = []
        self.legacy_cik_values: list[str] = []
        self.legacy_form_values: list[str] = []
        self.values: dict[str, list[str]] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lowered = tag.lower()
        values = dict(attrs)
        classes = set((values.get("class") or "").split())
        if lowered == "div":
            if (values.get("id") or "").lower() == "formname":
                self._form_header_capture = True
                self._form_header_parts = []
            elif classes.intersection({"formLabel", "infoHead"}):
                self._capture = "label"
                self._parts = []
            elif classes.intersection({"formValue", "info"}):
                self._capture = "value"
                self._parts = []
        elif lowered == "span" and "companyName" in classes:
            self._company_name_capture = True
        elif (
            lowered == "acronym"
            and self._company_name_capture
            and (values.get("title") or "").lower() == "central index key"
        ):
            self._cik_marker_pending = True
        elif lowered == "a" and self._company_name_capture and self._cik_marker_pending:
            self._cik_link_capture = True
            self._cik_link_parts = []

    def handle_data(self, data: str) -> None:
        if self._capture is not None:
            self._parts.append(data)
        if self._form_header_capture:
            self._form_header_parts.append(data)
        if self._cik_link_capture:
            self._cik_link_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        lowered = tag.lower()
        if lowered == "a" and self._cik_link_capture:
            value = " ".join("".join(self._cik_link_parts).split())
            match = re.match(r"^([0-9]{10})(?:\s|$)", value)
            self.filer_ciks.append(match.group(1) if match else value)
            self._cik_link_capture = False
            self._cik_marker_pending = False
            self._cik_link_parts = []
        elif lowered == "span" and self._company_name_capture:
            self._company_name_capture = False
            self._cik_marker_pending = False
        elif lowered == "div":
            if self._form_header_capture:
                value = " ".join("".join(self._form_header_parts).split())
                match = re.match(r"^Form\s+([^\s]+)", value, re.IGNORECASE)
                self.form_headers.append(match.group(1) if match else value)
                self._form_header_capture = False
                self._form_header_parts = []
            if self._capture is None:
                return
            value = " ".join("".join(self._parts).split())
            if self._capture == "label":
                self._pending_label = value
            elif self._pending_label:
                label = self._pending_label.strip().lower()
                self.values.setdefault(label, []).append(value)
                if label == "cik":
                    self.legacy_cik_values.append(value)
                if label in {"form", "filing type", "conformed submission type"}:
                    self.legacy_form_values.append(value)
                self._pending_label = None
            self._capture = None
            self._parts = []


def _metadata_value(
    metadata: Mapping[str, list[str]], aliases: tuple[str, ...], *, required: bool
) -> str | None:
    found = [value for key in aliases for value in metadata.get(key, [])]
    if len(found) > 1 or (required and len(found) != 1):
        raise SECDocumentAcquisitionError("INDEX_HEADER_METADATA_NOT_UNIQUE")
    return found[0] if found else None


def _parse_index_date(value: str, label: str) -> date:
    for pattern in ("%Y-%m-%d", "%Y%m%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(value, pattern).date()
        except ValueError:
            pass
    raise SECDocumentAcquisitionError(f"INDEX_HEADER_{label}_INVALID")


def verify_sec_filing_index(
    raw_index: bytes, plan: SECDocumentAcquisitionPlan
) -> dict[str, object]:
    """Verify exact original and SEC-generated rows before instance intent."""

    if (
        type(raw_index) is not bytes
        or not raw_index
        or len(raw_index) > plan.max_index_bytes
    ):
        raise SECDocumentAcquisitionError("INDEX_BYTES_OUTSIDE_PLAN_BOUND")
    try:
        source = raw_index.decode("utf-8", errors="strict")
    except UnicodeError:
        try:
            source = raw_index.decode("latin-1", errors="strict")
        except UnicodeError:
            raise SECDocumentAcquisitionError("INDEX_ENCODING_UNSUPPORTED") from None
    parser = _IndexTableParser()
    metadata_parser = _IndexMetadataParser()
    try:
        parser.feed(source)
        parser.close()
        metadata_parser.feed(source)
        metadata_parser.close()
    except Exception as error:
        raise SECDocumentAcquisitionError("INDEX_HTML_MALFORMED") from error
    if parser.table_counts != {"DOCUMENT FORMAT FILES": 1, "DATA FILES": 1}:
        raise SECDocumentAcquisitionError("INDEX_REQUIRED_TABLES_NOT_UNIQUE")

    original = [
        row
        for row in parser.tables["DOCUMENT FORMAT FILES"]
        if row.sequence == plan.original_document_sequence
        and row.document_name == plan.original_document_name
        and row.document_type.upper() == plan.original_document_type
        and row.description.strip().upper()
        == plan.original_document_description.strip().upper()
    ]
    generated = [
        row
        for row in parser.tables["DATA FILES"]
        if row.sequence == plan.instance_document_sequence
        and row.document_name == plan.instance_document_name
        and row.document_type.upper() == plan.instance_document_type
        and row.description.strip().upper()
        == plan.instance_document_description.strip().upper()
        and row.size_bytes == plan.instance_document_size_bytes
    ]
    if len(original) != 1 or len(generated) != 1:
        raise SECDocumentAcquisitionError("EXACT_DOCUMENT_ROWS_NOT_UNIQUE")
    if _canonical_index_row_url(original[0].href, plan) != plan.original_document_url:
        raise SECDocumentAcquisitionError("ORIGINAL_DOCUMENT_PATH_MISMATCH")
    if _canonical_index_row_url(generated[0].href, plan) != plan.instance_document_url:
        raise SECDocumentAcquisitionError("GENERATED_INSTANCE_PATH_MISMATCH")
    metadata = metadata_parser.values
    if not metadata_parser.filer_ciks:
        raise SECDocumentAcquisitionError("INDEX_FILER_CIK_MISSING")
    if len(metadata_parser.filer_ciks) != 1:
        raise SECDocumentAcquisitionError("INDEX_FILER_CIK_NOT_UNIQUE")
    if metadata_parser.legacy_cik_values:
        raise SECDocumentAcquisitionError("INDEX_CIK_METADATA_CONFLICT")
    header_cik = metadata_parser.filer_ciks[0]
    if not metadata_parser.form_headers:
        raise SECDocumentAcquisitionError("INDEX_FILING_HEADER_FORM_MISSING")
    if len(metadata_parser.form_headers) != 1:
        raise SECDocumentAcquisitionError("INDEX_FILING_HEADER_FORM_NOT_UNIQUE")
    if metadata_parser.legacy_form_values:
        raise SECDocumentAcquisitionError("INDEX_FORM_METADATA_CONFLICT")
    header_form = metadata_parser.form_headers[0]
    header_filing_date = _metadata_value(
        metadata, ("filing date", "filed as of date"), required=True
    )
    header_period_end = _metadata_value(metadata, ("period of report",), required=True)
    header_accession = _metadata_value(
        metadata, ("accession number", "accession"), required=False
    )
    accepted = _metadata_value(metadata, ("accepted", "acceptance"), required=False)
    if not header_cik or not header_cik.isdigit():
        raise SECDocumentAcquisitionError("INDEX_HEADER_CIK_INVALID")
    if header_cik.zfill(10) != plan.issuer_cik:
        raise SECDocumentAcquisitionError("INDEX_HEADER_CIK_MISMATCH")
    if header_form != plan.filing_form:
        raise SECDocumentAcquisitionError("INDEX_HEADER_FORM_MISMATCH")
    if _parse_index_date(header_filing_date, "FILING_DATE") != plan.filing_date:
        raise SECDocumentAcquisitionError("INDEX_HEADER_FILING_DATE_MISMATCH")
    if _parse_index_date(header_period_end, "PERIOD_OF_REPORT") != plan.period_end:
        raise SECDocumentAcquisitionError("INDEX_HEADER_PERIOD_MISMATCH")
    if header_accession is not None and header_accession.replace(
        "-", ""
    ) != plan.accession.replace("-", ""):
        raise SECDocumentAcquisitionError("INDEX_HEADER_ACCESSION_MISMATCH")
    raw_digest = hashlib.sha256(raw_index).hexdigest()
    return {
        "schema": _MANIFEST_SCHEMA,
        "plan_id": plan.plan_id,
        "attempt_id": str(plan.attempt_id),
        "issuer_cik": plan.issuer_cik,
        "accession": plan.accession,
        "filing_form": plan.filing_form,
        "filing_date": plan.filing_date.isoformat(),
        "period_end": plan.period_end.isoformat(),
        "index_url": plan.index_url,
        "index_header": {
            "issuer_cik": header_cik,
            "issuer_cik_source": "SEC_FILER_IDENTITY",
            "filing_form": header_form,
            "filing_form_source": "SEC_FILING_HEADER",
            "filing_date": header_filing_date,
            "filing_date_source": "SEC_INDEX_HEADER",
            "period_of_report": header_period_end,
            "period_of_report_source": "SEC_INDEX_HEADER",
            "accession": header_accession,
            "accession_source": (
                "SEC_INDEX_HEADER"
                if header_accession is not None
                else "CANONICAL_INDEX_URL"
            ),
            "accepted_raw": accepted,
            "accepted_raw_source": (
                "SEC_INDEX_HEADER" if accepted is not None else "NOT_PRESENT"
            ),
            "accepted_is_publication_time": False,
        },
        "index_response_sha256": raw_digest,
        "index_response_length": len(raw_index),
        "original_document": {
            "name": original[0].document_name,
            "sequence": original[0].sequence,
            "type": original[0].document_type,
            "description": original[0].description,
            "url": plan.original_document_url,
            "provenance": "ORIGINAL_FILER_SUBMITTED_INLINE_XBRL_DOCUMENT",
        },
        "generated_instance": {
            "name": generated[0].document_name,
            "sequence": generated[0].sequence,
            "type": generated[0].document_type,
            "description": generated[0].description,
            "url": plan.instance_document_url,
            "size_bytes_from_index": generated[0].size_bytes,
            "artifact_kind": "SEC_GENERATED_EXTRACTED_XBRL_INSTANCE",
            "provenance": "SEC_GENERATED_EXTRACTED_INSTANCE_NOT_ORIGINAL_EX101_INS",
        },
        "same_accession_cik_archive_path": True,
        "verified_before_instance_request_intent": True,
    }


def _canonical_index_row_url(href: str, plan: SECDocumentAcquisitionPlan) -> str:
    parsed = urlsplit(href)
    if parsed.fragment:
        raise SECDocumentAcquisitionError("INDEX_ROW_FRAGMENT_NOT_ALLOWED")
    if parsed.scheme or parsed.netloc:
        if parsed.scheme != "https" or parsed.netloc != "www.sec.gov":
            raise SECDocumentAcquisitionError("INDEX_ROW_LINK_OUTSIDE_SEC")
        path = parsed.path
        if path == "/ix":
            query = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True)
            if set(query) != {"doc"} or len(query["doc"]) != 1:
                raise SECDocumentAcquisitionError("IXBRL_VIEWER_WRAPPER_MALFORMED")
            path = query["doc"][0]
        elif parsed.query:
            raise SECDocumentAcquisitionError("INDEX_ROW_QUERY_NOT_ALLOWED")
    else:
        if parsed.path == "/ix":
            query = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True)
            if set(query) != {"doc"} or len(query["doc"]) != 1:
                raise SECDocumentAcquisitionError("IXBRL_VIEWER_WRAPPER_MALFORMED")
            path = query["doc"][0]
        else:
            path = parsed.path
            if parsed.query:
                raise SECDocumentAcquisitionError("INDEX_ROW_QUERY_NOT_ALLOWED")
    expected = urlsplit(plan.index_url).path.rsplit("/", 1)[0]
    if not path.startswith(expected + "/") or path.rsplit("/", 1)[-1] not in {
        plan.original_document_name,
        plan.instance_document_name,
    }:
        raise SECDocumentAcquisitionError("INDEX_ROW_PATH_NOT_SAME_ACCESSION")
    return f"https://www.sec.gov{path}"


@dataclass(frozen=True, slots=True)
class _StoredRequest:
    ordinal: int
    label: str
    intent_path: Path
    raw_path: Path
    receipt_path: Path
    terminal_path: Path
    response_sha256: str | None = None
    response_length: int | None = None
    received_at: datetime | None = None
    complete: bool = False


class SECDocumentFileEvidenceStore:
    """Create-once request-scoped custody for one B1-A attempt."""

    def __init__(
        self,
        plan: SECDocumentAcquisitionPlan,
        *,
        root_override: str | Path | None = None,
    ) -> None:
        if type(plan) is not SECDocumentAcquisitionPlan:
            raise TypeError("SECDocumentFileEvidenceStore requires the exact plan type")
        if plan.attempt_id != canonical_sec_document_attempt_id(plan):
            raise ValueError("plan attempt ID is not canonical")
        base = (
            Path(root_override)
            if root_override is not None
            else Path(plan.evidence_root)
        )
        self._root = base / str(plan.attempt_id)
        self._base = base
        self._plan = plan
        self._requests: dict[int, _StoredRequest] = {}
        self._mode: str | None = None

    @property
    def attempt_root(self) -> Path:
        return self._root

    @property
    def evidence_root(self) -> Path:
        return self._base

    def is_bound_to(self, plan: SECDocumentAcquisitionPlan) -> bool:
        return (
            type(plan) is SECDocumentAcquisitionPlan
            and self._plan.plan_id == plan.plan_id
            and self._root.name == str(plan.attempt_id)
            and self._plan.attempt_id == canonical_sec_document_attempt_id(plan)
        )

    def reserve_attempt(self, plan: SECDocumentAcquisitionPlan, *, mode: str) -> bool:
        if not self.is_bound_to(plan):
            raise ValueError("evidence store is bound to another plan")
        if mode not in {"FAKE", "REAL"}:
            raise ValueError("acquisition mode must be explicitly FAKE or REAL")
        self._reject_reparse(self._root.parent)
        try:
            self._root.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            return False
        self._reject_reparse(self._root)
        manifest = plan.to_manifest()
        manifest["mode"] = mode
        _write_once(self._root / "plan.json", _canonical_json_bytes(manifest))
        self._mode = mode
        return True

    def write_authority_evidence(
        self, admission: SECSourceAdmission, authorization: SECDocumentAuthorization
    ) -> None:
        if (
            type(admission) is not SECSourceAdmission
            or type(authorization) is not SECDocumentAuthorization
            or not self._plan.source_matches(
                admission.source_head, admission.source_tree
            )
            or admission.evidence_bytes is None
            or authorization.authorization_record_bytes is None
        ):
            raise ValueError("actual exact-bound authority bytes are required")
        if (
            hashlib.sha256(admission.evidence_bytes).hexdigest()
            != admission.evidence_sha256
            or hashlib.sha256(authorization.authorization_record_bytes).hexdigest()
            != authorization.review_record_sha256
        ):
            raise ValueError("authority bytes do not match their reviewed digests")
        folder = self._root / "authorities"
        folder.mkdir(exist_ok=False)
        self._reject_reparse(folder)
        _write_once(folder / "source-admission.json", admission.evidence_bytes)
        _write_once(
            folder / "effect-authorization.json",
            authorization.authorization_record_bytes,
        )

    def write_request_intent(
        self, ordinal: int, label: str, material: Mapping[str, object]
    ) -> Path:
        expected = {1: "index", 2: "instance"}
        if expected.get(ordinal) != label or ordinal in self._requests:
            raise ValueError("request ordinal or label is outside the two-request plan")
        endpoint = self._plan.requested_endpoints[ordinal - 1]
        expected_accept = "text/html" if ordinal == 1 else "application/xml"
        if (
            material.get("plan_id") != self._plan.plan_id
            or material.get("attempt_id") != str(self._plan.attempt_id)
            or material.get("mode") != self._mode
            or material.get("ordinal") != ordinal
            or material.get("label") != label
            or material.get("method") != "GET"
            or material.get("endpoint") != endpoint
            or material.get("accept_header") != expected_accept
            or material.get("accept_encoding") != "identity"
            or material.get("request_parameters") != []
            or material.get("automatic_retry") is not False
            or material.get("max_request_attempts_for_endpoint") != 1
        ):
            raise ValueError("request intent is not the exact endpoint-bound plan")
        if ordinal == 2:
            manifest_path = self._root / "manifest-verification.json"
            first_terminal = self._root / "requests" / "01-index" / "terminal.json"
            if not manifest_path.is_file() or not first_terminal.is_file():
                raise ValueError(
                    "exact index verification must precede instance intent"
                )
            manifest = _read_unique_json(manifest_path)
            terminal = _read_unique_json(first_terminal)
            index_raw_path = self._root / "requests" / "01-index" / "raw.bin"
            index_receipt_path = self._root / "requests" / "01-index" / "receipt.json"
            index_raw = index_raw_path.read_bytes()
            index_receipt = _read_unique_json(index_receipt_path)
            if (
                manifest.get("schema") != _MANIFEST_SCHEMA
                or manifest.get("plan_id") != self._plan.plan_id
                or terminal.get("status") != SECRequestStatus.MANIFEST_VERIFIED.value
                or hashlib.sha256(index_raw).hexdigest()
                != index_receipt.get("raw_sha256")
                or len(index_raw) != index_receipt.get("raw_length")
                or verify_sec_filing_index(index_raw, self._plan).get(
                    "index_response_sha256"
                )
                != manifest.get("index_response_sha256")
                or terminal.get("manifest_verification_sha256")
                != hashlib.sha256(manifest_path.read_bytes()).hexdigest()
                or material.get("manifest_verification_sha256")
                != hashlib.sha256(manifest_path.read_bytes()).hexdigest()
            ):
                raise ValueError(
                    "first request terminal does not prove exact index rows"
                )
        folder = self._root / "requests" / f"{ordinal:02d}-{label}"
        folder.mkdir(parents=True, exist_ok=False)
        self._reject_reparse(folder)
        intent_path = folder / "intent.json"
        raw_path = folder / "raw.bin"
        receipt_path = folder / "receipt.json"
        terminal_path = folder / "terminal.json"
        _write_once(intent_path, _canonical_json_bytes(dict(material)))
        self._requests[ordinal] = _StoredRequest(
            ordinal,
            label,
            intent_path,
            raw_path,
            receipt_path,
            terminal_path,
        )
        return intent_path

    def write_response(
        self,
        ordinal: int,
        raw: bytes,
        receipt: Mapping[str, object],
        *,
        received_at: datetime | None,
        complete: bool,
        bytes_received: int | None,
    ) -> _StoredRequest:
        current = self._requests.get(ordinal)
        if (
            current is None
            or current.raw_path.exists()
            or current.receipt_path.exists()
        ):
            raise ValueError("response has no unique durable request intent")
        if type(raw) is not bytes:
            raise TypeError("raw transport body must be bytes")
        max_bytes = (
            self._plan.max_index_bytes
            if ordinal == 1
            else self._plan.max_instance_bytes
        )
        if len(raw) > max_bytes + 1:
            raise ValueError("raw response exceeds bounded custody allowance")
        self._reject_reparse(current.raw_path.parent)
        _write_once(current.raw_path, raw)
        digest = hashlib.sha256(raw).hexdigest()
        preserved = current.raw_path.read_bytes()
        if preserved != raw or hashlib.sha256(preserved).hexdigest() != digest:
            raise OSError("custodied response bytes differ from transport bytes")
        details = {
            **dict(receipt),
            "raw_sha256": digest,
            "raw_length": len(raw),
            "response_bytes_received": bytes_received,
            "body_complete": complete,
            "received_at": received_at.isoformat() if received_at else None,
            "receipt_semantics": "LOCAL_FIRST_RECEIPT_NOT_PUBLICATION_TIME",
        }
        self._reject_reparse(current.receipt_path.parent)
        _write_once(current.receipt_path, _canonical_json_bytes(details))
        updated = _StoredRequest(
            current.ordinal,
            current.label,
            current.intent_path,
            current.raw_path,
            current.receipt_path,
            current.terminal_path,
            digest,
            len(raw),
            received_at,
            complete,
        )
        self._requests[ordinal] = updated
        return updated

    def write_request_terminal(
        self, ordinal: int, material: Mapping[str, object]
    ) -> None:
        current = self._requests.get(ordinal)
        if current is None or current.terminal_path.exists():
            raise ValueError("request terminal is missing an intent or already exists")
        self._reject_reparse(current.terminal_path.parent)
        receipt = _read_unique_json(current.receipt_path)
        raw = current.raw_path.read_bytes()
        if (
            material.get("plan_id") != self._plan.plan_id
            or material.get("attempt_id") != str(self._plan.attempt_id)
            or material.get("mode") != self._mode
            or material.get("ordinal") != ordinal
            or material.get("label") != current.label
            or material.get("response_sha256") != hashlib.sha256(raw).hexdigest()
            or material.get("response_length") != len(raw)
            or material.get("received_at") != receipt.get("received_at")
            or material.get("response_complete") != receipt.get("body_complete")
        ):
            raise ValueError("request terminal does not bind its raw response receipt")
        _write_once(current.terminal_path, _canonical_json_bytes(dict(material)))

    def write_manifest_verification(self, material: Mapping[str, object]) -> str:
        path = self._root / "manifest-verification.json"
        self._reject_reparse(self._root)
        index = self._requests.get(1)
        if (
            index is None
            or index.label != "index"
            or not index.raw_path.is_file()
            or not index.receipt_path.is_file()
        ):
            raise ValueError("index raw response and receipt are required")
        receipt = _read_unique_json(index.receipt_path)
        raw_index = index.raw_path.read_bytes()
        if hashlib.sha256(raw_index).hexdigest() != receipt.get("raw_sha256") or len(
            raw_index
        ) != receipt.get("raw_length"):
            raise ValueError(
                "custodied index bytes changed before manifest verification"
            )
        expected_manifest = verify_sec_filing_index(raw_index, self._plan)
        if any(material.get(key) != value for key, value in expected_manifest.items()):
            raise ValueError("manifest verification differs from preserved index bytes")
        if (
            receipt.get("body_complete") is not True
            or receipt.get("status_code") != 200
            or receipt.get("final_url") != self._plan.index_url
            or receipt.get("content_encoding", "identity").strip().lower()
            not in {"", "identity"}
            or material.get("schema") != _MANIFEST_SCHEMA
            or material.get("plan_id") != self._plan.plan_id
            or material.get("attempt_id") != str(self._plan.attempt_id)
            or material.get("issuer_cik") != self._plan.issuer_cik
            or material.get("accession") != self._plan.accession
            or material.get("filing_form") != self._plan.filing_form
            or material.get("index_url") != self._plan.index_url
            or material.get("index_response_sha256") != receipt.get("raw_sha256")
            or material.get("index_response_length") != receipt.get("raw_length")
        ):
            raise ValueError(
                "manifest verification does not bind the exact index bytes"
            )
        _write_once(path, _canonical_json_bytes(dict(material)))
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def write_terminal(self, material: Mapping[str, object]) -> None:
        path = self._root / "terminal.json"
        self._reject_reparse(self._root)
        _write_once(path, _canonical_json_bytes(dict(material)))

    def request_artifacts(self) -> tuple[_StoredRequest, ...]:
        return tuple(self._requests[index] for index in sorted(self._requests))

    @staticmethod
    def _reject_reparse(target: Path) -> None:
        absolute = Path(os.path.abspath(target))
        current = Path(absolute.anchor)
        for part in absolute.parts[1:]:
            current = current / part
            if not current.exists():
                continue
            info = current.lstat()
            attributes = getattr(info, "st_file_attributes", 0)
            if stat.S_ISLNK(info.st_mode) or attributes & getattr(
                stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400
            ):
                raise OSError("custody path contains a reparse point")


def is_valid_sec_document_production_boundary(
    plan: SECDocumentAcquisitionPlan, evidence_store: object
) -> bool:
    """Pure exact-type guard for the separate manually invoked real boundary."""

    return (
        type(plan) is SECDocumentAcquisitionPlan
        and type(evidence_store) is SECDocumentFileEvidenceStore
        and plan.evidence_root == str(_EVIDENCE_ROOT)
        and Path(os.path.abspath(evidence_store.evidence_root))
        == Path(os.path.abspath(_EVIDENCE_ROOT))
        and plan.attempt_id == canonical_sec_document_attempt_id(plan)
        and evidence_store.is_bound_to(plan)
    )


def sec_document_evidence_root() -> Path:
    return _EVIDENCE_ROOT


def acquire_sec_documents_synthetically(
    plan: SECDocumentAcquisitionPlan,
    admission: SECSourceAdmission,
    authorization: SECDocumentAuthorization,
    transport: SECInertDocumentFakeTransport,
    evidence_store: SECDocumentFileEvidenceStore,
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    monotonic: Callable[[], float] = time.monotonic,
) -> SECDocumentAcquisitionResult:
    """Run only an explicitly synthetic fake transport; never creates PM2C data."""

    return _acquire_sec_documents(
        plan,
        admission,
        authorization,
        transport,
        evidence_store,
        mode="FAKE",
        now=now,
        monotonic=monotonic,
        authorization_recheck=None,
    )


def _acquire_sec_documents(
    plan: SECDocumentAcquisitionPlan,
    admission: SECSourceAdmission,
    authorization: SECDocumentAuthorization,
    transport: SECDocumentTransport,
    evidence_store: SECDocumentFileEvidenceStore,
    *,
    mode: str,
    now: Callable[[], datetime],
    monotonic: Callable[[], float],
    authorization_recheck: Callable[[], bool] | None,
) -> SECDocumentAcquisitionResult:
    if type(plan) is not SECDocumentAcquisitionPlan:
        raise TypeError("the exact immutable SEC document plan is required")
    if type(admission) is not SECSourceAdmission or not plan.source_matches(
        admission.source_head, admission.source_tree
    ):
        return _result(
            plan,
            evidence_store,
            SECDocumentAcquisitionOutcome.SOURCE_ADMISSION_FAILED,
            "EXACT_FEATURE_AND_PROSPECTIVE_DEVELOP_ADMISSION_REQUIRED",
            mode,
            _Counters(),
        )
    current = normalize_utc(now(), "current time")
    if type(authorization) is not SECDocumentAuthorization or not authorization.matches(
        plan, admission, current
    ):
        return _result(
            plan,
            evidence_store,
            SECDocumentAcquisitionOutcome.EFFECT_AUTHORIZATION_FAILED,
            "SEPARATE_TWO_REQUEST_PLAN_BOUND_EFFECT_AUTHORIZATION_REQUIRED",
            mode,
            _Counters(),
        )
    if (
        (mode == "FAKE" and type(transport) is not SECInertDocumentFakeTransport)
        or (mode == "REAL" and not isinstance(transport, SECDocumentTransport))
        or type(evidence_store) is not SECDocumentFileEvidenceStore
        or not evidence_store.is_bound_to(plan)
    ):
        return _result(
            plan,
            evidence_store,
            SECDocumentAcquisitionOutcome.EFFECT_AUTHORIZATION_FAILED,
            "EXPLICIT_TRANSPORT_AND_CREATE_ONCE_EVIDENCE_STORE_REQUIRED",
            mode,
            _Counters(),
        )
    if mode == "REAL" and not is_valid_sec_document_production_boundary(
        plan, evidence_store
    ):
        return _result(
            plan,
            evidence_store,
            SECDocumentAcquisitionOutcome.EFFECT_AUTHORIZATION_FAILED,
            "CANONICAL_ONE_SHOT_EVIDENCE_STORE_REQUIRED",
            mode,
            _Counters(),
        )
    if mode == "REAL" and not sec_source_is_currently_admitted(
        plan, require_integrated_develop=True, admission=admission
    ):
        return _result(
            plan,
            evidence_store,
            SECDocumentAcquisitionOutcome.SOURCE_ADMISSION_FAILED,
            "CURRENT_FEATURE_AND_PROSPECTIVE_DEVELOP_ADMISSION_FAILED",
            mode,
            _Counters(),
        )
    if not _authorization_is_current(
        plan,
        admission,
        authorization,
        now=now,
        authorization_recheck=authorization_recheck,
    ):
        return _result(
            plan,
            evidence_store,
            SECDocumentAcquisitionOutcome.EFFECT_AUTHORIZATION_FAILED,
            "EFFECT_AUTHORIZATION_EXPIRED_OR_EVIDENCE_CHANGED_AFTER_ADMISSION",
            mode,
            _Counters(),
        )
    try:
        if not evidence_store.reserve_attempt(plan, mode=mode):
            return _result(
                plan,
                evidence_store,
                SECDocumentAcquisitionOutcome.ATTEMPT_CONSUMED,
                "ATTEMPT_ID_ALREADY_CONSUMED",
                mode,
                _Counters(),
            )
    except (OSError, ValueError, RuntimeError):
        return _result(
            plan,
            evidence_store,
            SECDocumentAcquisitionOutcome.EVIDENCE_WRITE_FAILED,
            "ATTEMPT_RESERVATION_FAILED",
            mode,
            _Counters(),
        )

    counters = _Counters(started_at=monotonic())
    try:
        evidence_store.write_authority_evidence(admission, authorization)
    except (OSError, ValueError, RuntimeError, TypeError):
        return _finish(
            plan,
            evidence_store,
            SECDocumentAcquisitionOutcome.EVIDENCE_WRITE_FAILED,
            "REVIEWED_AUTHORITY_EVIDENCE_CUSTODY_FAILED",
            mode,
            counters,
        )

    specs = (
        (1, "index", plan.index_url, "text/html", plan.max_index_bytes),
        (
            2,
            "instance",
            plan.instance_document_url,
            "application/xml",
            plan.max_instance_bytes,
        ),
    )
    manifest_digest: str | None = None
    for ordinal, label, url, accept, max_bytes in specs:
        if counters.elapsed(monotonic) >= plan.total_time_limit_seconds:
            return _finish(
                plan,
                evidence_store,
                SECDocumentAcquisitionOutcome.PROVIDER_FAILED,
                "TOTAL_TIME_LIMIT_REACHED_BEFORE_NEXT_REQUEST",
                mode,
                counters,
                manifest_digest=manifest_digest,
            )
        intent = {
            "schema": "arch152-pm2d-b1-a-sec-document-request-intent/v1",
            "plan_id": plan.plan_id,
            "attempt_id": str(plan.attempt_id),
            "mode": mode,
            "ordinal": ordinal,
            "label": label,
            "method": "GET",
            "endpoint": url,
            "accept_header": accept,
            "accept_encoding": "identity",
            "user_agent_sha256": hashlib.sha256(
                plan.user_agent.encode("utf-8")
            ).hexdigest(),
            "request_parameters": [],
            "max_response_bytes": max_bytes,
            "total_time_limit_seconds": plan.total_time_limit_seconds,
            "request_timeout_seconds": plan.request_timeout_seconds,
            "automatic_retry": False,
            "max_request_attempts_for_endpoint": 1,
            "durable_intent_recorded_at": normalize_utc(
                now(), "intent time"
            ).isoformat(),
        }
        if ordinal == 2:
            intent["manifest_verification_sha256"] = manifest_digest
        try:
            evidence_store.write_request_intent(ordinal, label, intent)
        except (OSError, ValueError, RuntimeError, TypeError):
            return _finish(
                plan,
                evidence_store,
                SECDocumentAcquisitionOutcome.EVIDENCE_WRITE_FAILED,
                "DURABLE_REQUEST_INTENT_FAILED",
                mode,
                counters,
                manifest_digest=manifest_digest,
            )
        counters.request_intents += 1
        live_source_ok = mode != "REAL" or sec_source_is_currently_admitted(
            plan, require_integrated_develop=True, admission=admission
        )
        if not live_source_ok or not _authorization_is_current(
            plan,
            admission,
            authorization,
            now=now,
            authorization_recheck=authorization_recheck,
        ):
            _store_no_response(
                evidence_store,
                ordinal,
                label,
                intent,
                reason="AUTHORITY_RECHECK_FAILED_AFTER_DURABLE_INTENT",
                now=now,
                counters=counters,
            )
            return _finish(
                plan,
                evidence_store,
                SECDocumentAcquisitionOutcome.EFFECT_AUTHORIZATION_FAILED,
                "AUTHORITY_RECHECK_FAILED_AFTER_DURABLE_INTENT",
                mode,
                counters,
                manifest_digest=manifest_digest,
            )

        remaining = plan.total_time_limit_seconds - counters.elapsed(monotonic)
        if remaining <= 0:
            _store_no_response(
                evidence_store,
                ordinal,
                label,
                intent,
                reason="TOTAL_TIME_LIMIT_REACHED_BEFORE_PROVIDER_CALL",
                now=now,
                counters=counters,
            )
            return _finish(
                plan,
                evidence_store,
                SECDocumentAcquisitionOutcome.PROVIDER_FAILED,
                "TOTAL_TIME_LIMIT_REACHED_BEFORE_PROVIDER_CALL",
                mode,
                counters,
                manifest_digest=manifest_digest,
            )
        counters.provider_invocations += 1
        try:
            response = transport.get(
                url,
                user_agent=plan.user_agent,
                accept_header=accept,
                timeout_seconds=plan.request_timeout_seconds,
                total_time_limit_seconds=remaining,
                max_bytes=max_bytes,
            )
        except SECDocumentTransportFailure as error:
            partial = error.partial_body
            received = error.response_bytes_received
            if received is not None:
                counters.add_received(received)
            else:
                counters.received_unknown = True
            try:
                artifact = evidence_store.write_response(
                    ordinal,
                    partial,
                    {
                        **error.response_metadata,
                        "status_code": error.response_metadata.get("status_code"),
                        "final_url": error.response_metadata.get("final_url"),
                        "content_type": error.response_metadata.get("content_type"),
                        "content_encoding": error.response_metadata.get(
                            "content_encoding", "identity"
                        ),
                        "provider_failure": error.reason_code,
                    },
                    received_at=None,
                    complete=False,
                    bytes_received=received,
                )
                evidence_store.write_request_terminal(
                    ordinal,
                    _request_terminal(
                        plan,
                        ordinal,
                        label,
                        SECRequestStatus.PROVIDER_FAILED,
                        error.reason_code,
                        mode,
                        artifact,
                        counters,
                    ),
                )
            except (OSError, ValueError, RuntimeError, TypeError):
                return _finish(
                    plan,
                    evidence_store,
                    SECDocumentAcquisitionOutcome.EVIDENCE_WRITE_FAILED,
                    "FAILED_RESPONSE_CUSTODY_FAILED",
                    mode,
                    counters,
                    manifest_digest=manifest_digest,
                )
            return _finish(
                plan,
                evidence_store,
                SECDocumentAcquisitionOutcome.PROVIDER_FAILED,
                error.reason_code,
                mode,
                counters,
                manifest_digest=manifest_digest,
            )
        except (OSError, TimeoutError, ValueError, RuntimeError):
            _store_no_response(
                evidence_store,
                ordinal,
                label,
                intent,
                reason="PROVIDER_TRANSPORT_FAILED_BYTES_UNKNOWN",
                now=now,
                counters=counters,
            )
            counters.received_unknown = True
            return _finish(
                plan,
                evidence_store,
                SECDocumentAcquisitionOutcome.PROVIDER_FAILED,
                "PROVIDER_TRANSPORT_FAILED_BYTES_UNKNOWN",
                mode,
                counters,
                manifest_digest=manifest_digest,
            )

        if type(response) is not SECDocumentTransportResponse:
            raise TypeError("transport returned an unsupported response type")
        received_at = normalize_utc(response.received_at, "transport receipt time")
        counters.add_received(len(response.body))
        if counters.elapsed(monotonic) > plan.total_time_limit_seconds:
            response_reason = "TOTAL_TIME_LIMIT_EXCEEDED_AFTER_RESPONSE"
        else:
            response_reason = _validate_response(response, url, accept, max_bytes)
        preserved_body = (
            response.body
            if len(response.body) <= max_bytes
            else response.body[: max_bytes + 1]
        )
        body_fully_preserved = response.body_complete and len(preserved_body) == len(
            response.body
        )
        try:
            artifact = evidence_store.write_response(
                ordinal,
                preserved_body,
                {
                    "status_code": response.status_code,
                    "final_url": response.final_url,
                    "content_type": response.content_type,
                    "content_encoding": response.content_encoding,
                    "declared_content_length": response.declared_content_length,
                },
                received_at=received_at,
                complete=body_fully_preserved,
                bytes_received=len(response.body),
            )
        except (OSError, ValueError, RuntimeError, TypeError):
            return _finish(
                plan,
                evidence_store,
                SECDocumentAcquisitionOutcome.EVIDENCE_WRITE_FAILED,
                "RESPONSE_CUSTODY_FAILED",
                mode,
                counters,
                manifest_digest=manifest_digest,
            )
        if body_fully_preserved:
            counters.response_documents += 1
            counters.response_bytes += len(preserved_body)
        if response_reason is not None:
            outcome = (
                SECDocumentAcquisitionOutcome.INDEX_REJECTED
                if ordinal == 1
                else SECDocumentAcquisitionOutcome.INSTANCE_REJECTED
            )
            evidence_store.write_request_terminal(
                ordinal,
                _request_terminal(
                    plan,
                    ordinal,
                    label,
                    SECRequestStatus.RESPONSE_REJECTED,
                    response_reason,
                    mode,
                    artifact,
                    counters,
                ),
            )
            return _finish(
                plan,
                evidence_store,
                outcome,
                response_reason,
                mode,
                counters,
                manifest_digest=manifest_digest,
            )
        if ordinal == 1:
            try:
                verified_manifest = verify_sec_filing_index(response.body, plan)
                verified_manifest["manifest_verified_at"] = normalize_utc(
                    now(), "manifest verification time"
                ).isoformat()
                manifest_digest = evidence_store.write_manifest_verification(
                    verified_manifest
                )
                evidence_store.write_request_terminal(
                    ordinal,
                    _request_terminal(
                        plan,
                        ordinal,
                        label,
                        SECRequestStatus.MANIFEST_VERIFIED,
                        "EXACT_INDEX_ROWS_VERIFIED_BEFORE_INSTANCE_INTENT",
                        mode,
                        artifact,
                        counters,
                        manifest_verification_sha256=manifest_digest,
                    ),
                )
            except (OSError, ValueError, RuntimeError, TypeError) as error:
                code = (
                    error.args[0]
                    if isinstance(error, SECDocumentAcquisitionError) and error.args
                    else "INDEX_MANIFEST_VERIFICATION_FAILED"
                )
                evidence_store.write_request_terminal(
                    ordinal,
                    _request_terminal(
                        plan,
                        ordinal,
                        label,
                        SECRequestStatus.RESPONSE_REJECTED,
                        str(code),
                        mode,
                        artifact,
                        counters,
                    ),
                )
                return _finish(
                    plan,
                    evidence_store,
                    SECDocumentAcquisitionOutcome.MANIFEST_REJECTED,
                    str(code),
                    mode,
                    counters,
                    manifest_digest=None,
                )
        else:
            evidence_store.write_request_terminal(
                ordinal,
                _request_terminal(
                    plan,
                    ordinal,
                    label,
                    SECRequestStatus.DOCUMENT_STORED,
                    "SEC_GENERATED_EXTRACTED_INSTANCE_CUSTODIED",
                    mode,
                    artifact,
                    counters,
                    manifest_verification_sha256=manifest_digest,
                ),
            )

    return _finish(
        plan,
        evidence_store,
        SECDocumentAcquisitionOutcome.DOCUMENTS_ACQUIRED_FOR_REVIEW,
        "EXACT_INDEX_ROW_AND_SEC_GENERATED_INSTANCE_CUSTODIED",
        mode,
        counters,
        manifest_digest=manifest_digest,
    )


class _Counters:
    def __init__(self, *, started_at: float | None = None) -> None:
        self.started_at = time.monotonic() if started_at is None else started_at
        self.provider_invocations = 0
        self.request_intents = 0
        self.response_documents = 0
        self.response_bytes = 0
        self.response_bytes_received = 0
        self.received_unknown = False

    def elapsed(self, monotonic: Callable[[], float]) -> float:
        return max(0.0, monotonic() - self.started_at)

    def add_received(self, value: int) -> None:
        if type(value) is not int or value < 0:
            self.received_unknown = True
            return
        self.response_bytes_received += value

    def freeze(self) -> SECDocumentAcquisitionCounters:
        return SECDocumentAcquisitionCounters(
            provider_invocations=self.provider_invocations,
            request_intents=self.request_intents,
            response_documents=self.response_documents,
            response_bytes=self.response_bytes,
            response_bytes_received=(
                None if self.received_unknown else self.response_bytes_received
            ),
        )


def sec_document_acquisition_preflight_result(
    plan: SECDocumentAcquisitionPlan,
    outcome: SECDocumentAcquisitionOutcome,
    reason_code: str,
) -> SECDocumentAcquisitionResult:
    """Build a no-effect preflight result for the isolated manual boundary."""

    if type(plan) is not SECDocumentAcquisitionPlan:
        raise TypeError("the exact SEC document plan is required")
    if outcome not in {
        SECDocumentAcquisitionOutcome.SOURCE_ADMISSION_FAILED,
        SECDocumentAcquisitionOutcome.EFFECT_AUTHORIZATION_FAILED,
    }:
        raise ValueError("only source or effect preflight failures are supported")
    if not isinstance(reason_code, str) or not reason_code:
        raise ValueError("a fixed preflight reason code is required")
    store = SECDocumentFileEvidenceStore(plan)
    return _result(plan, store, outcome, reason_code, "REAL", _Counters())


def dispatch_authorized_sec_document_acquisition(
    plan: SECDocumentAcquisitionPlan,
    admission: SECSourceAdmission,
    authorization: SECDocumentAuthorization,
    transport: SECDocumentTransport,
    evidence_store: SECDocumentFileEvidenceStore,
    *,
    authorization_recheck: Callable[[], bool],
) -> SECDocumentAcquisitionResult:
    """Companion-only real dispatcher; route checks must isolate its caller.

    It accepts only actual record-backed admission and effect-review values,
    the one canonical file store, and a mandatory fresh authority callback.
    Application, source-admission, test, and CI modules must never call it.
    """

    if type(plan) is not SECDocumentAcquisitionPlan:
        raise TypeError("the exact SEC document plan is required")
    if (
        type(admission) is not SECSourceAdmission
        or admission.evidence_path is None
        or admission.evidence_bytes is None
        or hashlib.sha256(admission.evidence_bytes).hexdigest()
        != admission.evidence_sha256
        or not plan.source_matches(admission.source_head, admission.source_tree)
    ):
        return sec_document_acquisition_preflight_result(
            plan,
            SECDocumentAcquisitionOutcome.SOURCE_ADMISSION_FAILED,
            "ACTUAL_RECORD_BACKED_SOURCE_ADMISSION_REQUIRED",
        )
    try:
        reread_admission = load_sec_source_admission_record(
            admission.evidence_path, plan
        )
    except (OSError, ValueError, RuntimeError, TypeError):
        return sec_document_acquisition_preflight_result(
            plan,
            SECDocumentAcquisitionOutcome.SOURCE_ADMISSION_FAILED,
            "ACTUAL_RECORD_BACKED_SOURCE_ADMISSION_REQUIRED",
        )
    if reread_admission != admission:
        return sec_document_acquisition_preflight_result(
            plan,
            SECDocumentAcquisitionOutcome.SOURCE_ADMISSION_FAILED,
            "SOURCE_ADMISSION_BYTES_CHANGED_AFTER_LOAD",
        )
    if (
        type(authorization) is not SECDocumentAuthorization
        or authorization.authorization_record_path is None
        or authorization.authorization_record_bytes is None
        or hashlib.sha256(authorization.authorization_record_bytes).hexdigest()
        != authorization.review_record_sha256
        or not authorization.matches(plan, admission, datetime.now(UTC))
        or not callable(authorization_recheck)
    ):
        return sec_document_acquisition_preflight_result(
            plan,
            SECDocumentAcquisitionOutcome.EFFECT_AUTHORIZATION_FAILED,
            "ACTUAL_CURRENT_TWO_REQUEST_PLAN_BOUND_EFFECT_AUTHORIZATION_REQUIRED",
        )
    try:
        reread_authorization = load_sec_document_effect_authorization_record(
            authorization.authorization_record_path,
            plan,
            admission,
            datetime.now(UTC),
        )
    except (OSError, ValueError, RuntimeError, TypeError):
        return sec_document_acquisition_preflight_result(
            plan,
            SECDocumentAcquisitionOutcome.EFFECT_AUTHORIZATION_FAILED,
            "ACTUAL_CURRENT_TWO_REQUEST_PLAN_BOUND_EFFECT_AUTHORIZATION_REQUIRED",
        )
    if reread_authorization != authorization:
        return sec_document_acquisition_preflight_result(
            plan,
            SECDocumentAcquisitionOutcome.EFFECT_AUTHORIZATION_FAILED,
            "EFFECT_AUTHORIZATION_BYTES_CHANGED_AFTER_LOAD",
        )
    if (
        type(evidence_store) is not SECDocumentFileEvidenceStore
        or not is_valid_sec_document_production_boundary(plan, evidence_store)
        or not isinstance(transport, SECDocumentTransport)
    ):
        return sec_document_acquisition_preflight_result(
            plan,
            SECDocumentAcquisitionOutcome.EFFECT_AUTHORIZATION_FAILED,
            "CANONICAL_STORE_AND_SEC_TRANSPORT_REQUIRED",
        )
    return _acquire_sec_documents(
        plan,
        admission,
        authorization,
        transport,
        evidence_store,
        mode="REAL",
        now=lambda: datetime.now(UTC),
        monotonic=time.monotonic,
        authorization_recheck=authorization_recheck,
    )


def _authorization_is_current(
    plan: SECDocumentAcquisitionPlan,
    admission: SECSourceAdmission,
    authorization: SECDocumentAuthorization,
    *,
    now: Callable[[], datetime],
    authorization_recheck: Callable[[], bool] | None,
) -> bool:
    try:
        if not authorization.matches(plan, admission, normalize_utc(now(), "time")):
            return False
        if authorization_recheck is not None and not authorization_recheck():
            return False
        return authorization.matches(plan, admission, normalize_utc(now(), "time"))
    except (OSError, ValueError, RuntimeError, TypeError):
        return False


def _validate_response(
    response: SECDocumentTransportResponse,
    expected_url: str,
    accept_header: str,
    max_bytes: int,
) -> str | None:
    if response.final_url != expected_url:
        return "FINAL_URL_MISMATCH_OR_REDIRECT"
    if response.status_code != 200:
        return "HTTP_STATUS_NOT_SUCCESS"
    if response.content_encoding.strip().lower() not in {"", "identity"}:
        return "CONTENT_ENCODING_NOT_IDENTITY"
    media = response.content_type.split(";", 1)[0].strip().lower()
    accepted = (
        {"text/html", "application/xhtml+xml"}
        if accept_header == "text/html"
        else {"application/xml", "text/xml"}
    )
    if media not in accepted:
        return "CONTENT_TYPE_NOT_EXPECTED_DOCUMENT"
    if type(response.body) is not bytes or len(response.body) > max_bytes:
        return "RESPONSE_BYTES_OUTSIDE_PLAN_BOUND"
    if type(response.body_complete) is not bool or not response.body_complete:
        return "RESPONSE_BODY_INCOMPLETE"
    if response.declared_content_length is not None:
        declared = response.declared_content_length
        if not declared.isdigit() or int(declared) != len(response.body):
            return "CONTENT_LENGTH_MISMATCH"
    return None


def _request_terminal(
    plan: SECDocumentAcquisitionPlan,
    ordinal: int,
    label: str,
    status: SECRequestStatus,
    reason: str,
    mode: str,
    artifact: _StoredRequest,
    counters: _Counters,
    *,
    manifest_verification_sha256: str | None = None,
) -> dict[str, object]:
    return {
        "schema": "arch152-pm2d-b1-a-sec-document-request-terminal/v1",
        "plan_id": plan.plan_id,
        "attempt_id": str(plan.attempt_id),
        "mode": mode,
        "ordinal": ordinal,
        "label": label,
        "status": status.value,
        "reason_code": reason,
        "response_sha256": artifact.response_sha256,
        "response_length": artifact.response_length,
        "received_at": artifact.received_at.isoformat()
        if artifact.received_at
        else None,
        "response_complete": artifact.complete,
        "manifest_verification_sha256": manifest_verification_sha256,
        "counters": _counter_manifest(counters.freeze()),
        "automatic_retry": False,
    }


def _store_no_response(
    evidence_store: SECDocumentFileEvidenceStore,
    ordinal: int,
    label: str,
    intent: Mapping[str, object],
    *,
    reason: str,
    now: Callable[[], datetime],
    counters: _Counters,
) -> None:
    try:
        artifact = evidence_store.write_response(
            ordinal,
            b"",
            {
                "status_code": None,
                "final_url": None,
                "content_type": None,
                "content_encoding": None,
                "not_dispatched": True,
                "reason_code": reason,
            },
            received_at=None,
            complete=False,
            bytes_received=0,
        )
        evidence_store.write_request_terminal(
            ordinal,
            {
                "schema": "arch152-pm2d-b1-a-sec-document-request-terminal/v1",
                "plan_id": intent.get("plan_id"),
                "attempt_id": intent.get("attempt_id"),
                "mode": intent.get("mode"),
                "ordinal": ordinal,
                "label": label,
                "status": SECRequestStatus.NOT_DISPATCHED.value,
                "reason_code": reason,
                "response_sha256": artifact.response_sha256,
                "response_length": 0,
                "received_at": None,
                "response_complete": False,
                "counters": _counter_manifest(counters.freeze()),
                "automatic_retry": False,
            },
        )
    except (OSError, ValueError, RuntimeError, TypeError):
        raise


def _counter_manifest(counters: SECDocumentAcquisitionCounters) -> dict[str, object]:
    return {
        "provider_invocations": counters.provider_invocations,
        "request_intents": counters.request_intents,
        "response_documents": counters.response_documents,
        "response_bytes": counters.response_bytes,
        "response_bytes_received": counters.response_bytes_received,
        "credential_reads": 0,
        "account_reads": 0,
        "ai_calls": 0,
        "broker_effects": 0,
        "production_mutations": 0,
        "source_facts_created": 0,
    }


def _result(
    plan: SECDocumentAcquisitionPlan,
    store: SECDocumentFileEvidenceStore,
    outcome: SECDocumentAcquisitionOutcome,
    reason: str,
    mode: str,
    counters: _Counters,
    *,
    manifest_digest: str | None = None,
) -> SECDocumentAcquisitionResult:
    artifacts = tuple(
        SECDocumentRequestArtifacts(
            ordinal=item.ordinal,
            label=item.label,
            intent_path=str(item.intent_path),
            raw_path=str(item.raw_path),
            receipt_path=str(item.receipt_path),
            terminal_path=str(item.terminal_path),
            response_sha256=item.response_sha256,
            response_length=item.response_length,
            received_at=item.received_at,
            complete=item.complete,
        )
        for item in store.request_artifacts()
    )
    return SECDocumentAcquisitionResult(
        outcome=outcome,
        reason_code=reason,
        mode=mode,
        plan_id=plan.plan_id,
        attempt_id=plan.attempt_id,  # type: ignore[arg-type]
        expected_source_head=plan.expected_source_head,
        expected_source_tree=plan.expected_source_tree,
        issuer_cik=plan.issuer_cik,
        accession=plan.accession,
        filing_form=plan.filing_form,
        index_url=plan.index_url,
        original_document_name=plan.original_document_name,
        original_document_sequence=plan.original_document_sequence,
        original_document_type=plan.original_document_type,
        original_document_url=plan.original_document_url,
        instance_document_name=plan.instance_document_name,
        instance_document_sequence=plan.instance_document_sequence,
        instance_document_type=plan.instance_document_type,
        instance_document_url=plan.instance_document_url,
        instance_artifact_kind="SEC_GENERATED_EXTRACTED_XBRL_INSTANCE",
        evidence_root=str(store.evidence_root),
        attempt_root=str(store.attempt_root),
        manifest_verification_sha256=manifest_digest,
        requests=artifacts,
        counters=counters.freeze(),
        source_fact_created=False,
        public_availability_witness="UNPROVEN",
        security_identity_witness="UNPROVEN",
    )


def _finish(
    plan: SECDocumentAcquisitionPlan,
    store: SECDocumentFileEvidenceStore,
    outcome: SECDocumentAcquisitionOutcome,
    reason: str,
    mode: str,
    counters: _Counters,
    *,
    manifest_digest: str | None = None,
) -> SECDocumentAcquisitionResult:
    result = _result(
        plan,
        store,
        outcome,
        reason,
        mode,
        counters,
        manifest_digest=manifest_digest,
    )
    if not store.attempt_root.exists():
        return result
    try:
        store.write_terminal(
            {
                "schema": _RESULT_SCHEMA,
                "plan_id": result.plan_id,
                "attempt_id": str(result.attempt_id),
                "mode": result.mode,
                "outcome": result.outcome.value,
                "reason_code": result.reason_code,
                "source_head": result.expected_source_head,
                "source_tree": result.expected_source_tree,
                "issuer_cik": result.issuer_cik,
                "accession": result.accession,
                "filing_form": result.filing_form,
                "index_url": result.index_url,
                "original_document": {
                    "name": result.original_document_name,
                    "sequence": result.original_document_sequence,
                    "type": result.original_document_type,
                    "url": result.original_document_url,
                },
                "generated_instance": {
                    "name": result.instance_document_name,
                    "sequence": result.instance_document_sequence,
                    "type": result.instance_document_type,
                    "url": result.instance_document_url,
                    "artifact_kind": result.instance_artifact_kind,
                },
                "manifest_verification_sha256": result.manifest_verification_sha256,
                "requests": [
                    {
                        "ordinal": request.ordinal,
                        "label": request.label,
                        "intent_path": request.intent_path,
                        "raw_path": request.raw_path,
                        "receipt_path": request.receipt_path,
                        "terminal_path": request.terminal_path,
                        "response_sha256": request.response_sha256,
                        "response_length": request.response_length,
                        "received_at": (
                            request.received_at.isoformat()
                            if request.received_at
                            else None
                        ),
                        "complete": request.complete,
                    }
                    for request in result.requests
                ],
                "counters": _counter_manifest(result.counters),
                "source_fact_created": False,
                "public_availability_witness": "UNPROVEN",
                "security_identity_witness": "UNPROVEN",
                "automatic_retry": False,
            }
        )
    except (OSError, ValueError, RuntimeError, TypeError):
        return _result(
            plan,
            store,
            SECDocumentAcquisitionOutcome.EVIDENCE_WRITE_FAILED,
            "OVERALL_TERMINAL_CUSTODY_FAILED",
            mode,
            counters,
            manifest_digest=manifest_digest,
        )
    return result


def load_sec_document_effect_authorization_record(
    path: str | Path,
    plan: SECDocumentAcquisitionPlan,
    admission: SECSourceAdmission,
    now: datetime,
) -> SECDocumentAuthorization:
    """Load a separate exact B1-A two-request short-lived review record."""

    _record, raw, _digest, record_path = _read_external_json_record(path)
    return validate_sec_document_effect_authorization_record_bytes(
        raw,
        plan,
        admission,
        now,
        evidence_path=str(record_path),
    )


def validate_sec_document_effect_authorization_record_bytes(
    raw: bytes,
    plan: SECDocumentAcquisitionPlan,
    admission: SECSourceAdmission,
    now: datetime,
    *,
    evidence_path: str | None = None,
) -> SECDocumentAuthorization:
    """Validate actual B1-A approval bytes for reuse by offline evidence readers."""

    if type(raw) is not bytes or not raw or len(raw) > _MAX_AUTHORITY_RECORD_BYTES:
        raise SECDocumentAcquisitionError("EFFECT_AUTHORIZATION_BYTES_SIZE_INVALID")
    try:
        record = json.loads(
            raw.decode("utf-8", errors="strict"),
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeError, ValueError, json.JSONDecodeError):
        raise SECDocumentAcquisitionError(
            "EFFECT_AUTHORIZATION_BYTES_JSON_INVALID"
        ) from None
    if not isinstance(record, dict):
        raise SECDocumentAcquisitionError("EFFECT_AUTHORIZATION_BYTES_ROOT_INVALID")
    digest = hashlib.sha256(raw).hexdigest()
    required = {
        "schema",
        "decision",
        "authorization_id",
        "plan_id",
        "approved_source_head",
        "approved_source_tree",
        "approved_attempt_id",
        "source_admission_sha256",
        "reviewed_by",
        "issued_at",
        "expires_at",
        "max_requests",
        "max_requests_per_endpoint",
        "automatic_retry",
    }
    if set(record) != required:
        raise SECDocumentAcquisitionError("EFFECT_AUTHORIZATION_RECORD_SHAPE_INVALID")
    if (
        record["schema"] != _AUTHORIZATION_SCHEMA
        or record["decision"] != "APPROVED"
        or record["plan_id"] != plan.plan_id
        or record["approved_source_head"] != plan.expected_source_head
        or record["approved_source_tree"] != plan.expected_source_tree
        or record["approved_attempt_id"] != str(plan.attempt_id)
        or record["source_admission_sha256"] != admission.evidence_sha256
        or type(record["max_requests"]) is not int
        or record["max_requests"] != 2
        or type(record["max_requests_per_endpoint"]) is not int
        or record["max_requests_per_endpoint"] != 1
        or record["automatic_retry"] is not False
    ):
        raise SECDocumentAcquisitionError("EFFECT_AUTHORIZATION_NOT_EXACTLY_PLAN_BOUND")
    if not isinstance(record["issued_at"], str) or not isinstance(
        record["expires_at"], str
    ):
        raise SECDocumentAcquisitionError("EFFECT_AUTHORIZATION_WINDOW_INVALID")
    try:
        issued = datetime.fromisoformat(record["issued_at"])
        expires = datetime.fromisoformat(record["expires_at"])
        authorization = SECDocumentAuthorization(
            authorization_id=record["authorization_id"],
            approved_plan_id=record["plan_id"],
            approved_source_head=record["approved_source_head"],
            approved_source_tree=record["approved_source_tree"],
            approved_attempt_id=plan.attempt_id,  # type: ignore[arg-type]
            source_admission_sha256=record["source_admission_sha256"],
            reviewed_by=record["reviewed_by"],
            issued_at=issued,
            expires_at=expires,
            review_record_sha256=digest,
            authorization_record_path=evidence_path,
            authorization_record_bytes=raw,
            max_requests=record["max_requests"],
            max_requests_per_endpoint=record["max_requests_per_endpoint"],
            automatic_retry=record["automatic_retry"],
        )
    except (TypeError, ValueError):
        raise SECDocumentAcquisitionError(
            "EFFECT_AUTHORIZATION_RECORD_INVALID"
        ) from None
    if not authorization.matches(plan, admission, now):
        raise SECDocumentAcquisitionError("EFFECT_AUTHORIZATION_EXPIRED_OR_MISMATCHED")
    return authorization


def _read_external_json_record(
    path: str | Path,
) -> tuple[dict[str, object], bytes, str, Path]:
    candidate = Path(path)
    if not candidate.is_absolute() or ".." in candidate.parts:
        raise SECDocumentAcquisitionError("AUTHORITY_PATH_NOT_ABSOLUTE_OR_CONTAINED")
    try:
        relative = candidate.resolve(strict=True).relative_to(_EVIDENCE_BASE.resolve())
    except (OSError, ValueError):
        raise SECDocumentAcquisitionError("AUTHORITY_PATH_OUTSIDE_F_AI_TEMP") from None
    if not relative.parts:
        raise SECDocumentAcquisitionError("AUTHORITY_PATH_IS_EXTERNAL_ROOT")
    SECDocumentFileEvidenceStore._reject_reparse(candidate)
    if not candidate.is_file():
        raise SECDocumentAcquisitionError("AUTHORITY_RECORD_MISSING")
    try:
        with candidate.open("rb") as handle:
            raw = handle.read(_MAX_AUTHORITY_RECORD_BYTES + 1)
    except OSError as error:
        raise SECDocumentAcquisitionError("AUTHORITY_RECORD_READ_FAILED") from error
    if not raw or len(raw) > _MAX_AUTHORITY_RECORD_BYTES:
        raise SECDocumentAcquisitionError("AUTHORITY_RECORD_SIZE_INVALID")
    try:
        value = json.loads(
            raw.decode("utf-8", errors="strict"),
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeError, ValueError, json.JSONDecodeError):
        raise SECDocumentAcquisitionError("AUTHORITY_RECORD_JSON_INVALID") from None
    if not isinstance(value, dict):
        raise SECDocumentAcquisitionError("AUTHORITY_RECORD_ROOT_NOT_OBJECT")
    return value, raw, hashlib.sha256(raw).hexdigest(), candidate


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _read_unique_json(path: Path) -> dict[str, object]:
    raw = path.read_bytes()
    value = json.loads(
        raw.decode("utf-8", errors="strict"),
        object_pairs_hook=_unique_json_object,
        parse_constant=_reject_json_constant,
    )
    if not isinstance(value, dict):
        raise ValueError("custody JSON record root must be an object")
    return value


def _reject_json_constant(value: str) -> object:
    raise ValueError(f"unsupported JSON constant: {value}")


def _write_once(path: Path, body: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as handle:
        handle.write(body)
        handle.flush()
        os.fsync(handle.fileno())


def _canonical_json_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
