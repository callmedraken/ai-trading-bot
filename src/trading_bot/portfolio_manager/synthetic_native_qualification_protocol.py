"""Closed, provider-free wire protocol for the PM native containment check."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

_ATTEMPT = re.compile(r"[0-9a-f]{32}\Z")
_OBJECT_ID = re.compile(r"[0-9a-f]{40}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
MAX_REQUEST_FRAME_BYTES = 4096
MAX_REPLY_FRAME_BYTES = 4096
LOOPBACK_ADDRESS = "127.0.0.1"
LOOPBACK_PORT = 18765
LOOPBACK_PATH = "/synthetic/qualification"

# Closed, sanitized worker exit-code classification (never 0, never 259/STILL_ACTIVE).
WORKER_EXIT_ARGUMENT_OR_RUNTIME_REJECTED = 10
WORKER_EXIT_ISOLATED_IMPORT_FAILED = 11
WORKER_EXIT_REQUEST_READ_OR_DECODE_FAILED = 12
WORKER_EXIT_REQUEST_BINDING_REJECTED = 13
WORKER_EXIT_CLAIM_REJECTED = 14
WORKER_EXIT_LISTENER_BIND_OR_LISTEN_FAILED = 15
WORKER_EXIT_HANDSHAKE_FAILED = 16
WORKER_EXIT_REPLY_PUBLICATION_FAILED = 17
WORKER_EXIT_DEADLINE_EXPIRED = 18
WORKER_EXIT_UNEXPECTED_ERROR = 2

WORKER_FAILURE_EXIT_REASONS: dict[int, str] = {
    WORKER_EXIT_ARGUMENT_OR_RUNTIME_REJECTED: "WORKER_ARGUMENT_OR_RUNTIME_REJECTED",
    WORKER_EXIT_ISOLATED_IMPORT_FAILED: "WORKER_ISOLATED_IMPORT_FAILED",
    WORKER_EXIT_REQUEST_READ_OR_DECODE_FAILED: "WORKER_REQUEST_READ_OR_DECODE_FAILED",
    WORKER_EXIT_REQUEST_BINDING_REJECTED: "WORKER_REQUEST_BINDING_REJECTED",
    WORKER_EXIT_CLAIM_REJECTED: "WORKER_CLAIM_REJECTED",
    WORKER_EXIT_LISTENER_BIND_OR_LISTEN_FAILED: "WORKER_LISTENER_BIND_OR_LISTEN_FAILED",
    WORKER_EXIT_HANDSHAKE_FAILED: "WORKER_HANDSHAKE_FAILED",
    WORKER_EXIT_REPLY_PUBLICATION_FAILED: "WORKER_REPLY_PUBLICATION_FAILED",
    WORKER_EXIT_DEADLINE_EXPIRED: "WORKER_DEADLINE_EXPIRED",
    WORKER_EXIT_UNEXPECTED_ERROR: "WORKER_UNEXPECTED_ERROR",
}


def classify_synthetic_worker_exit_code(exit_code: int | None) -> str | None:
    """Map a nonzero worker exit code to a closed, sanitized reason code."""
    if type(exit_code) is not int or exit_code == 0:
        return None
    return WORKER_FAILURE_EXIT_REASONS.get(exit_code, "WORKER_EXIT_UNCLASSIFIED")


class SyntheticNativeProtocolError(ValueError):
    """The synthetic qualification frame was malformed or misbound."""


@dataclass(frozen=True, slots=True)
class SyntheticLoopbackEndpoint:
    address: str = LOOPBACK_ADDRESS
    port: int = LOOPBACK_PORT

    def __post_init__(self) -> None:
        if (
            type(self.address) is not str
            or self.address != LOOPBACK_ADDRESS
            or type(self.port) is not int
            or self.port != LOOPBACK_PORT
        ):
            raise ValueError("synthetic loopback endpoint is fixed")

    @property
    def redirect_uri(self) -> str:
        return f"http://{self.address}:{self.port}{LOOPBACK_PATH}"


@dataclass(frozen=True, slots=True)
class SyntheticNativeWorkerRequest:
    attempt_id: str
    expected_source_head: str
    expected_source_tree: str
    source_certification_run_id: int
    attempt_record_sha256: str
    worker_claim_sha256: str
    runtime_fingerprint: str
    environment_sha256: str
    entry_sha256: str
    executable_sha256: str
    deadline_monotonic_ns: int
    loopback_address: str = LOOPBACK_ADDRESS
    loopback_port: int = LOOPBACK_PORT

    def __post_init__(self) -> None:
        if (
            type(self.attempt_id) is not str
            or _ATTEMPT.fullmatch(self.attempt_id) is None
        ):
            raise SyntheticNativeProtocolError("attempt identity rejected")
        if any(
            type(value) is not str or _OBJECT_ID.fullmatch(value) is None
            for value in (self.expected_source_head, self.expected_source_tree)
        ):
            raise SyntheticNativeProtocolError("source identity rejected")
        if (
            type(self.source_certification_run_id) is not int
            or self.source_certification_run_id <= 0
            or type(self.deadline_monotonic_ns) is not int
            or self.deadline_monotonic_ns <= 0
        ):
            raise SyntheticNativeProtocolError("attempt deadline rejected")
        if any(
            type(value) is not str or _SHA256.fullmatch(value) is None
            for value in (
                self.attempt_record_sha256,
                self.worker_claim_sha256,
                self.runtime_fingerprint,
                self.environment_sha256,
                self.entry_sha256,
                self.executable_sha256,
            )
        ):
            raise SyntheticNativeProtocolError("claim identity rejected")
        if (
            self.loopback_address != LOOPBACK_ADDRESS
            or type(self.loopback_port) is not int
            or self.loopback_port != LOOPBACK_PORT
        ):
            raise SyntheticNativeProtocolError("synthetic endpoint rejected")


@dataclass(frozen=True, slots=True)
class SyntheticNativeWorkerReply:
    attempt_id: str
    expected_source_head: str
    expected_source_tree: str
    source_certification_run_id: int
    attempt_record_sha256: str
    worker_claim_sha256: str
    runtime_fingerprint: str
    environment_sha256: str
    process_id: int
    accepted_loopback_peer: bool


def encode_synthetic_native_request(request: SyntheticNativeWorkerRequest) -> bytes:
    if type(request) is not SyntheticNativeWorkerRequest:
        raise SyntheticNativeProtocolError("request type rejected")
    material = {
        "schema": "arch152-pm-operational-native-synthetic-request/v1",
        "attempt_id": request.attempt_id,
        "expected_source_head": request.expected_source_head,
        "expected_source_tree": request.expected_source_tree,
        "source_certification_run_id": request.source_certification_run_id,
        "attempt_record_sha256": request.attempt_record_sha256,
        "worker_claim_sha256": request.worker_claim_sha256,
        "runtime_fingerprint": request.runtime_fingerprint,
        "environment_sha256": request.environment_sha256,
        "entry_sha256": request.entry_sha256,
        "executable_sha256": request.executable_sha256,
        "deadline_monotonic_ns": request.deadline_monotonic_ns,
        "loopback_address": request.loopback_address,
        "loopback_port": request.loopback_port,
    }
    return _encode_frame(material, MAX_REQUEST_FRAME_BYTES)


def decode_synthetic_native_request(raw: bytes) -> SyntheticNativeWorkerRequest:
    material = _decode_frame(raw, MAX_REQUEST_FRAME_BYTES)
    expected = {
        "schema",
        "attempt_id",
        "expected_source_head",
        "expected_source_tree",
        "source_certification_run_id",
        "attempt_record_sha256",
        "worker_claim_sha256",
        "runtime_fingerprint",
        "environment_sha256",
        "entry_sha256",
        "executable_sha256",
        "deadline_monotonic_ns",
        "loopback_address",
        "loopback_port",
    }
    if type(material) is not dict or set(material) != expected:
        raise SyntheticNativeProtocolError("request fields rejected")
    if material.get("schema") != "arch152-pm-operational-native-synthetic-request/v1":
        raise SyntheticNativeProtocolError("request schema rejected")
    try:
        return SyntheticNativeWorkerRequest(
            **{key: material[key] for key in expected - {"schema"}}
        )
    except (KeyError, TypeError, ValueError):
        raise SyntheticNativeProtocolError("request values rejected") from None


def encode_synthetic_native_reply(reply: SyntheticNativeWorkerReply) -> bytes:
    if (
        type(reply) is not SyntheticNativeWorkerReply
        or type(reply.process_id) is not int
        or reply.process_id <= 0
        or type(reply.accepted_loopback_peer) is not bool
        or reply.accepted_loopback_peer is not True
    ):
        raise SyntheticNativeProtocolError("reply facts rejected")
    _validate_reply_identity(reply)
    material = {
        "schema": "arch152-pm-operational-native-synthetic-reply/v1",
        "attempt_id": reply.attempt_id,
        "expected_source_head": reply.expected_source_head,
        "expected_source_tree": reply.expected_source_tree,
        "source_certification_run_id": reply.source_certification_run_id,
        "attempt_record_sha256": reply.attempt_record_sha256,
        "worker_claim_sha256": reply.worker_claim_sha256,
        "runtime_fingerprint": reply.runtime_fingerprint,
        "environment_sha256": reply.environment_sha256,
        "process_id": reply.process_id,
        "accepted_loopback_peer": reply.accepted_loopback_peer,
    }
    return _encode_frame(material, MAX_REPLY_FRAME_BYTES)


def decode_synthetic_native_reply(raw: bytes) -> SyntheticNativeWorkerReply:
    material = _decode_frame(raw, MAX_REPLY_FRAME_BYTES)
    expected = {
        "schema",
        "attempt_id",
        "expected_source_head",
        "expected_source_tree",
        "source_certification_run_id",
        "attempt_record_sha256",
        "worker_claim_sha256",
        "runtime_fingerprint",
        "environment_sha256",
        "process_id",
        "accepted_loopback_peer",
    }
    if type(material) is not dict or set(material) != expected:
        raise SyntheticNativeProtocolError("reply fields rejected")
    if material.get("schema") != "arch152-pm-operational-native-synthetic-reply/v1":
        raise SyntheticNativeProtocolError("reply schema rejected")
    try:
        reply = SyntheticNativeWorkerReply(
            **{key: material[key] for key in expected - {"schema"}}
        )
    except (KeyError, TypeError):
        raise SyntheticNativeProtocolError("reply values rejected") from None
    if type(reply.process_id) is not int or reply.process_id <= 0:
        raise SyntheticNativeProtocolError("worker PID rejected")
    if (
        type(reply.accepted_loopback_peer) is not bool
        or not reply.accepted_loopback_peer
    ):
        raise SyntheticNativeProtocolError("loopback peer witness rejected")
    _validate_reply_identity(reply)
    return reply


def _validate_reply_identity(reply: SyntheticNativeWorkerReply) -> None:
    if (
        type(reply.attempt_id) is not str
        or _ATTEMPT.fullmatch(reply.attempt_id) is None
        or any(
            type(value) is not str or _OBJECT_ID.fullmatch(value) is None
            for value in (reply.expected_source_head, reply.expected_source_tree)
        )
        or type(reply.source_certification_run_id) is not int
        or reply.source_certification_run_id <= 0
        or any(
            type(value) is not str or _SHA256.fullmatch(value) is None
            for value in (
                reply.attempt_record_sha256,
                reply.worker_claim_sha256,
                reply.runtime_fingerprint,
                reply.environment_sha256,
            )
        )
    ):
        raise SyntheticNativeProtocolError("reply claim identity rejected")


def _encode_frame(material: dict[str, object], maximum: int) -> bytes:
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
    if len(raw) > maximum:
        raise SyntheticNativeProtocolError("frame exceeds its byte bound")
    return raw


def _decode_frame(raw: bytes, maximum: int) -> object:
    if (
        type(raw) is not bytes
        or not raw
        or len(raw) > maximum
        or not raw.endswith(b"\n")
        or b"\n" in raw[:-1]
    ):
        raise SyntheticNativeProtocolError("frame shape rejected")
    try:
        return json.loads(raw[:-1].decode("ascii"), object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, ValueError):
        raise SyntheticNativeProtocolError("frame encoding rejected") from None


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def synthetic_native_evidence_digest(raw: bytes) -> str:
    """Digest helper for deterministic protocol tests; evidence stays opaque."""
    return hashlib.sha256(raw).hexdigest()
