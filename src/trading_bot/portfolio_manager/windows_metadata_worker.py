"""Inert wire contract for the PM metadata containment worker.

This module deliberately has no provider factory, OAuth composition, native
handle access, command-line entry point, or application binding. A separately
reviewed composition must supply the worker operation before provider access
can occur.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, Protocol

from trading_bot.portfolio_manager.qualification_attempt import (
    PM2AMetadataAttemptOutcome,
    PM2AMetadataAttemptReservation,
    claim_pm2a_metadata_worker_attempt,
)

WORKER_REQUEST_SCHEMA: Final = "arch152-pm2a-metadata-worker-request/v1"
_MAX_REQUEST_BYTES: Final = 4096
_ATTEMPT_ID = re.compile(r"[0-9a-f]{32}\Z")
_OBJECT_ID = re.compile(r"[0-9a-f]{40}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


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
        ):
            raise MetadataWorkerProtocolError("worker request rejected")


@dataclass(frozen=True, slots=True)
class MetadataWorkerReply:
    attempt_id: str
    attempt_record_sha256: str
    worker_claim_sha256: str
    outcome: PM2AMetadataAttemptOutcome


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
        )
    except (KeyError, TypeError, MetadataWorkerProtocolError):
        raise MetadataWorkerProtocolError("worker request values rejected") from None
    if encode_metadata_worker_request(request) != raw:
        raise MetadataWorkerProtocolError("worker request is not canonical")
    return request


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
        request.attempt_id,
        request.attempt_record_sha256,
        claim_digest,
        outcome,
    )


def _remaining(monotonic_ns: Callable[[], int], deadline_ns: int) -> int:
    now = monotonic_ns()
    if type(now) is not int:
        return 0
    return deadline_ns - now
