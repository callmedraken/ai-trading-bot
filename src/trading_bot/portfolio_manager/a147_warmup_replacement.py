"""Proposed A147 warmup-only packet and create-once manifest contracts.

This module describes eight adjusted-signal requests and validates normalized
in-memory content. It performs no provider, filesystem input, credential, or
broker operation. Rights evidence and source authentication are represented as
typed, content-bound records, but no independent trust-root verifier is
configured; consequently this proposal cannot admit or qualify real data.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Final, Protocol
from uuid import UUID, uuid5

from trading_bot.domain import Symbol
from trading_bot.portfolio_manager.historical_research import (
    DATA_END_EXCLUSIVE,
    DATA_START,
    UNIVERSE,
    HistoricalBarsDataset,
    HistoricalBarsPage,
    HistoricalBarsRequest,
    HistoricalPriceBasis,
    HistoricalResponseReceipt,
    SymbolBars,
    build_alpaca_request,
    expected_session_dates,
    parse_alpaca_page,
)

SCHEMA = "pm-a147-warmup-replacement-manifest/v1"
IDENTITY_VERSION = "pm-a147-warmup-replacement-manifest-identity/v1"
_NAMESPACE = UUID("b320cfec-1384-57ae-9227-6edec321dbbf")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_REQUEST_COUNT = len(UNIVERSE)
_WARMUP_SHA256 = "ebe1839d510db0f24f58f9ebe02b7efb09221d4b8c06c23122f84912c3225214"


class WarmupReplacementError(ValueError):
    """The proposed replacement packet is malformed or out of frozen scope."""


class WarmupEvidenceKind(StrEnum):
    ENTITLEMENT = "ENTITLEMENT"
    INTERNAL_USE = "INTERNAL_RESEARCH_USE"
    RETENTION = "RETENTION"


class WarmupReadiness(StrEnum):
    STRUCTURALLY_VALID_UNVERIFIED = "STRUCTURALLY_VALID_UNVERIFIED"
    UNAVAILABLE_INDEPENDENT_VERIFIER_REQUIRED = (
        "UNAVAILABLE_INDEPENDENT_VERIFIER_REQUIRED"
    )


def a147_warmup_requests() -> tuple[HistoricalBarsRequest, ...]:
    """Return exactly eight adjusted-signal request descriptors, no raw panel."""

    return tuple(
        HistoricalBarsRequest(
            Symbol(symbol),
            HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL,
        )
        for symbol in UNIVERSE
    )


@dataclass(frozen=True, slots=True)
class A147RequestDescriptor:
    symbol: str
    basis: str
    method: str
    host: str
    target: str
    public_headers: tuple[tuple[str, str], ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "symbol": self.symbol,
            "basis": self.basis,
            "method": self.method,
            "host": self.host,
            "target": self.target,
            "public_headers": [list(item) for item in self.public_headers],
        }


def a147_request_descriptors() -> tuple[A147RequestDescriptor, ...]:
    """Expose the exact nonsecret wire descriptors without sending requests."""

    descriptors: list[A147RequestDescriptor] = []
    for request in a147_warmup_requests():
        built = build_alpaca_request(request)
        descriptors.append(
            A147RequestDescriptor(
                request.symbol.value,
                request.basis.value,
                built.method,
                built.host,
                built.target,
                tuple(built.public_headers),
            )
        )
    return tuple(descriptors)


@dataclass(frozen=True, slots=True)
class WarmupEvidenceReference:
    """Hash-addressed review evidence reference, never a rights assertion."""

    kind: WarmupEvidenceKind
    artifact_sha256: str
    artifact_version: str
    exact_scope_identity: str

    def __post_init__(self) -> None:
        if not isinstance(self.kind, WarmupEvidenceKind):
            raise TypeError("kind must be WarmupEvidenceKind")
        if _HEX64.fullmatch(self.artifact_sha256) is None:
            raise ValueError("artifact_sha256 must be lowercase SHA-256")
        for name in ("artifact_version", "exact_scope_identity"):
            value = getattr(self, name)
            if not isinstance(value, str) or _TOKEN.fullmatch(value) is None:
                raise ValueError(f"{name} must be a bounded token")

    def to_dict(self) -> dict[str, str]:
        return {
            "kind": self.kind.value,
            "artifact_sha256": self.artifact_sha256,
            "artifact_version": self.artifact_version,
            "exact_scope_identity": self.exact_scope_identity,
        }


@dataclass(frozen=True, slots=True)
class AuthenticatedResponseReceipt:
    """Source-signature material bound to one exact response receipt."""

    symbol: str
    request_target: str
    request_id: str
    response_sha256: str
    response_byte_length: int
    signature_algorithm: str
    signer_key_id: str
    signature_base64: str

    def __post_init__(self) -> None:
        if self.symbol not in UNIVERSE:
            raise ValueError("authenticated receipt symbol is outside the universe")
        if (
            not isinstance(self.request_target, str)
            or len(self.request_target) > 4096
            or not self.request_target.startswith("/v2/stocks/bars?")
            or any(character.isspace() for character in self.request_target)
        ):
            raise ValueError("request_target must be a bounded frozen endpoint target")
        for name in ("request_id", "signature_algorithm", "signer_key_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or _TOKEN.fullmatch(value) is None:
                raise ValueError(f"{name} must be a bounded token")
        if _HEX64.fullmatch(self.response_sha256) is None:
            raise ValueError("response_sha256 must be lowercase SHA-256")
        if type(self.response_byte_length) is not int or self.response_byte_length <= 0:
            raise ValueError("response_byte_length must be positive")
        if not isinstance(self.signature_base64, str) or not self.signature_base64:
            raise ValueError("signature_base64 must be nonempty")
        try:
            signature = base64.b64decode(self.signature_base64, validate=True)
        except (ValueError, TypeError):
            raise ValueError("signature_base64 is malformed") from None
        if not signature or len(signature) > 16 * 1024:
            raise ValueError("signature length is outside the fixed bound")

    def matches(self, receipt: HistoricalResponseReceipt) -> bool:
        return (
            type(receipt) is HistoricalResponseReceipt
            and receipt.basis is HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL
            and receipt.symbol.value == self.symbol
            and receipt.request_target == self.request_target
            and receipt.request_id == self.request_id
            and receipt.body_sha256 == self.response_sha256
            and receipt.body_byte_length == self.response_byte_length
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "symbol": self.symbol,
            "request_target": self.request_target,
            "request_id": self.request_id,
            "response_sha256": self.response_sha256,
            "response_byte_length": self.response_byte_length,
            "signature_algorithm": self.signature_algorithm,
            "signer_key_id": self.signer_key_id,
            "signature_base64": self.signature_base64,
        }


class A147WarmupPacketVerifier(Protocol):
    """Independent trust-root boundary; this repository has no implementation."""

    verifier_id: str
    verifier_version: str

    def verify(self, packet: A147WarmupPacket) -> A147VerifiedWarmupPacket: ...


@dataclass(frozen=True, slots=True)
class A147VerifiedWarmupPacket:
    """Verifier-issued capability tied to one packet and exact evidence set."""

    packet_identity: str
    verifier_id: str
    verifier_version: str
    verified_evidence: tuple[WarmupEvidenceKind, ...]
    authenticated_receipt_count: int
    normalized_content_sha256: str

    def __post_init__(self) -> None:
        for name in ("packet_identity", "verifier_id", "verifier_version"):
            value = getattr(self, name)
            if not isinstance(value, str) or _TOKEN.fullmatch(value) is None:
                raise ValueError(f"{name} must be a bounded token")
        if _HEX64.fullmatch(self.normalized_content_sha256) is None:
            raise ValueError("normalized content digest is invalid")
        expected = tuple(WarmupEvidenceKind)
        if self.verified_evidence != expected:
            raise ValueError("all entitlement/use/retention evidence must be verified")
        if self.authenticated_receipt_count != _REQUEST_COUNT:
            raise ValueError("all eight source receipts must be authenticated")


@dataclass(frozen=True, slots=True)
class A147WarmupPacket:
    """Normalized adjusted-only warmup and exact nonsecret source evidence."""

    dataset: HistoricalBarsDataset
    response_receipts: tuple[HistoricalResponseReceipt, ...]
    authenticated_receipts: tuple[AuthenticatedResponseReceipt, ...]
    evidence_references: tuple[WarmupEvidenceReference, ...]
    manifest: A147WarmupManifest = field(init=False)
    packet_identity: str = field(init=False)

    def __post_init__(self) -> None:
        if type(self.dataset) is not HistoricalBarsDataset:
            raise TypeError("dataset must be HistoricalBarsDataset")
        if self.dataset.basis is not HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL:
            raise WarmupReplacementError(
                "A147 warmup packet admits signal-adjusted data only"
            )
        if tuple(item.symbol.value for item in self.dataset.series) != UNIVERSE:
            raise WarmupReplacementError(
                "warmup dataset must use the exact ordered universe"
            )
        receipts = tuple(self.response_receipts)
        expected_targets = tuple(
            build_alpaca_request(request).target for request in a147_warmup_requests()
        )
        if (
            len(receipts) != _REQUEST_COUNT
            or any(type(item) is not HistoricalResponseReceipt for item in receipts)
            or tuple(item.symbol.value for item in receipts) != UNIVERSE
            or any(
                item.basis is not HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL
                for item in receipts
            )
            or tuple(item.request_target for item in receipts) != expected_targets
        ):
            raise WarmupReplacementError(
                "warmup requires eight ordered adjusted-only response receipts"
            )
        auth = tuple(self.authenticated_receipts)
        if (
            len(auth) != _REQUEST_COUNT
            or any(type(item) is not AuthenticatedResponseReceipt for item in auth)
            or tuple(item.symbol for item in auth) != UNIVERSE
            or any(
                not item.matches(receipt)
                for item, receipt in zip(auth, receipts, strict=True)
            )
        ):
            raise WarmupReplacementError(
                "authenticated receipts must bind each exact response"
            )
        evidence = tuple(self.evidence_references)
        if (
            len(evidence) != len(WarmupEvidenceKind)
            or any(type(item) is not WarmupEvidenceReference for item in evidence)
            or tuple(item.kind for item in evidence) != tuple(WarmupEvidenceKind)
        ):
            raise WarmupReplacementError(
                "entitlement, internal-use, and retention evidence are required"
            )
        exact_scope = a147_warmup_scope_identity(self.dataset)
        if any(item.exact_scope_identity != exact_scope for item in evidence):
            raise WarmupReplacementError(
                "evidence references must bind the exact normalized warmup scope"
            )
        dataset_bytes = self.dataset.to_json()
        packet_material = {
            "schema": SCHEMA,
            "dataset_identity": self.dataset.identity,
            "dataset_sha256": hashlib.sha256(dataset_bytes).hexdigest(),
            "dataset_byte_length": len(dataset_bytes),
            "receipts": [_receipt_material(item) for item in receipts],
            "authenticated_receipts": [item.to_dict() for item in auth],
            "evidence_references": [item.to_dict() for item in evidence],
        }
        packet_identity = str(
            uuid5(_NAMESPACE, _canonical_json(packet_material).decode("utf-8"))
        )
        manifest = A147WarmupManifest(
            packet_identity,
            self.dataset.identity,
            hashlib.sha256(dataset_bytes).hexdigest(),
            len(dataset_bytes),
            tuple(a147_request_descriptors()),
            receipts,
            auth,
            evidence,
        )
        object.__setattr__(self, "response_receipts", receipts)
        object.__setattr__(self, "authenticated_receipts", auth)
        object.__setattr__(self, "evidence_references", evidence)
        object.__setattr__(self, "packet_identity", packet_identity)
        object.__setattr__(self, "manifest", manifest)

    @property
    def real_source_eligible(self) -> bool:
        """Packet structure alone cannot qualify a source without a trust root."""

        return False

    @property
    def readiness(self) -> WarmupReadiness:
        return WarmupReadiness.UNAVAILABLE_INDEPENDENT_VERIFIER_REQUIRED

    @property
    def structural_status(self) -> WarmupReadiness:
        return WarmupReadiness.STRUCTURALLY_VALID_UNVERIFIED


@dataclass(frozen=True, slots=True)
class A147WarmupManifest:
    """Create-once proposal manifest binding eight receipts to normalized data."""

    packet_identity: str
    dataset_identity: str
    normalized_content_sha256: str
    normalized_byte_length: int
    request_descriptors: tuple[A147RequestDescriptor, ...]
    response_receipts: tuple[HistoricalResponseReceipt, ...]
    authenticated_receipts: tuple[AuthenticatedResponseReceipt, ...]
    evidence_references: tuple[WarmupEvidenceReference, ...]
    manifest_identity: str = field(init=False)

    def __post_init__(self) -> None:
        for name in ("packet_identity", "dataset_identity"):
            value = getattr(self, name)
            try:
                UUID(value)
            except (TypeError, ValueError):
                raise ValueError(f"{name} must be a UUID") from None
        if _HEX64.fullmatch(self.normalized_content_sha256) is None:
            raise ValueError("normalized_content_sha256 must be lowercase SHA-256")
        if (
            type(self.normalized_byte_length) is not int
            or self.normalized_byte_length <= 0
        ):
            raise ValueError("normalized_byte_length must be positive")
        if len(self.request_descriptors) != _REQUEST_COUNT:
            raise ValueError("manifest must bind exactly eight request descriptors")
        expected_descriptors = a147_request_descriptors()
        if self.request_descriptors != expected_descriptors:
            raise ValueError("manifest request descriptors differ from frozen scope")
        if len(self.response_receipts) != _REQUEST_COUNT:
            raise ValueError("manifest must bind exactly eight response receipts")
        if len(self.authenticated_receipts) != _REQUEST_COUNT:
            raise ValueError(
                "manifest must bind exactly eight authenticated response receipts"
            )
        for descriptor, receipt, auth_receipt in zip(
            expected_descriptors,
            self.response_receipts,
            self.authenticated_receipts,
            strict=True,
        ):
            if type(receipt) is not HistoricalResponseReceipt:
                raise ValueError("manifest response receipt type rejected")
            if (
                receipt.symbol.value != descriptor.symbol
                or receipt.basis is not HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL
                or receipt.request_target != descriptor.target
                or receipt.body_byte_length > 4 * 1024 * 1024
            ):
                raise ValueError("manifest response receipt differs from frozen scope")
            if type(auth_receipt) is not AuthenticatedResponseReceipt or not (
                auth_receipt.matches(receipt)
            ):
                raise ValueError("manifest authenticated receipt mismatch")
        if (
            type(self.evidence_references) is not tuple
            or len(self.evidence_references) != len(WarmupEvidenceKind)
            or any(
                type(item) is not WarmupEvidenceReference
                for item in self.evidence_references
            )
            or {item.kind for item in self.evidence_references}
            != set(WarmupEvidenceKind)
        ):
            raise ValueError(
                "manifest must bind entitlement, internal research use, "
                "and retention evidence"
            )
        material = self.to_dict(include_identity=False)
        identity = str(uuid5(_NAMESPACE, _canonical_json(material).decode("utf-8")))
        object.__setattr__(self, "manifest_identity", identity)

    def to_dict(self, *, include_identity: bool = True) -> dict[str, object]:
        value: dict[str, object] = {
            "schema": SCHEMA,
            "identity_version": IDENTITY_VERSION,
            "status": WarmupReadiness.STRUCTURALLY_VALID_UNVERIFIED.value,
            "packet_identity": self.packet_identity,
            "dataset_identity": self.dataset_identity,
            "normalized_content_sha256": self.normalized_content_sha256,
            "normalized_byte_length": self.normalized_byte_length,
            "date_start": DATA_START.date().isoformat(),
            "date_end_exclusive": DATA_END_EXCLUSIVE.date().isoformat(),
            "sessions_per_symbol": len(expected_session_dates()),
            "universe": list(UNIVERSE),
            "basis": HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL.value,
            "raw_execution_data_included": False,
            "requests": [item.to_dict() for item in self.request_descriptors],
            "response_receipts": [
                _receipt_material(item) for item in self.response_receipts
            ],
            "authenticated_source_receipts": [
                item.to_dict() for item in self.authenticated_receipts
            ],
            "rights_entitlement_use_retention_evidence": [
                item.to_dict() for item in self.evidence_references
            ],
            "verifier_status": "UNAVAILABLE_NO_INDEPENDENT_TRUST_ROOT",
            "real_source_eligible": False,
            "historical_warmup_pin_preserved": {
                "dataset_identity": "d5aa8ed7-b5cd-53a3-8671-5370f976e8e3",
                "sha256": _WARMUP_SHA256,
            },
        }
        if include_identity:
            value["manifest_identity"] = self.manifest_identity
        return value

    def to_json(self) -> bytes:
        return _canonical_json(self.to_dict())


def _receipt_material(receipt: HistoricalResponseReceipt) -> dict[str, object]:
    return {
        "basis": receipt.basis.value,
        "symbol": receipt.symbol.value,
        "request_target": receipt.request_target,
        "status": receipt.status,
        "request_id": receipt.request_id,
        "media_type": receipt.media_type,
        "body_sha256": receipt.body_sha256,
        "body_byte_length": receipt.body_byte_length,
    }


def compose_a147_warmup_packet(
    response_bodies: tuple[bytes, ...],
    response_receipts: tuple[HistoricalResponseReceipt, ...],
    authenticated_receipts: tuple[AuthenticatedResponseReceipt, ...],
    evidence_references: tuple[WarmupEvidenceReference, ...],
) -> A147WarmupPacket:
    """Hash and parse eight in-memory responses into a source-only packet.

    This entrypoint never opens files or sends requests. Raw response bytes are
    validated in memory and discarded after the strict existing parser returns
    immutable bars; only their exact digest/length receipts are retained.
    """

    if type(response_bodies) is not tuple or len(response_bodies) != _REQUEST_COUNT:
        raise WarmupReplacementError("exactly eight response bodies are required")
    if any(type(body) is not bytes or not body for body in response_bodies):
        raise TypeError("response_bodies must contain nonempty bytes")
    if type(response_receipts) is not tuple or len(response_receipts) != _REQUEST_COUNT:
        raise WarmupReplacementError("exactly eight response receipts are required")
    requests = a147_warmup_requests()
    pages: list[HistoricalBarsPage] = []
    for request, body, receipt in zip(
        requests, response_bodies, response_receipts, strict=True
    ):
        expected_target = build_alpaca_request(request).target
        if (
            type(receipt) is not HistoricalResponseReceipt
            or receipt.basis is not HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL
            or receipt.symbol != request.symbol
            or receipt.request_target != expected_target
            or receipt.body_sha256 != hashlib.sha256(body).hexdigest()
            or receipt.body_byte_length != len(body)
        ):
            raise WarmupReplacementError(
                "response body does not match its exact request receipt"
            )
        pages.append(parse_alpaca_page(body, request))
    series = tuple(
        SymbolBars(request.symbol, request.basis, page.bars)
        for request, page in zip(requests, pages, strict=True)
    )
    dataset = HistoricalBarsDataset(HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL, series)
    return A147WarmupPacket(
        dataset,
        response_receipts,
        authenticated_receipts,
        evidence_references,
    )


def a147_warmup_scope_identity(dataset: HistoricalBarsDataset) -> str:
    """Derive a stable scope ID for rights evidence tied to normalized content."""

    if type(dataset) is not HistoricalBarsDataset:
        raise TypeError("dataset must be HistoricalBarsDataset")
    if dataset.basis is not HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL:
        raise WarmupReplacementError("scope identity requires adjusted warmup only")
    return str(
        uuid5(
            _NAMESPACE,
            _canonical_json(
                {
                    "identity_version": IDENTITY_VERSION,
                    "dataset_identity": dataset.identity,
                    "dataset_content_sha256": hashlib.sha256(
                        dataset.to_json()
                    ).hexdigest(),
                    "requests": [item.to_dict() for item in a147_request_descriptors()],
                    "window": [
                        DATA_START.date().isoformat(),
                        DATA_END_EXCLUSIVE.date().isoformat(),
                    ],
                }
            ).decode("utf-8"),
        )
    )


def write_a147_warmup_manifest(path: Path, manifest: A147WarmupManifest) -> None:
    """Create one manifest once and verify its exact readback; never overwrite."""

    if not isinstance(path, Path) or type(manifest) is not A147WarmupManifest:
        raise WarmupReplacementError("Path and A147WarmupManifest values are required")
    if not path.parent.is_dir() or path.exists() or path.is_symlink():
        raise WarmupReplacementError("manifest destination is not create-only")
    body = manifest.to_json()
    try:
        with path.open("xb") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
    except (FileExistsError, OSError):
        raise WarmupReplacementError("manifest could not be created") from None
    try:
        if path.read_bytes() != body:
            raise WarmupReplacementError("manifest readback mismatch")
    except OSError:
        raise WarmupReplacementError("manifest readback failed") from None


def _canonical_json(value: object) -> bytes:
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError):
        raise WarmupReplacementError("manifest is not canonical JSON") from None


PRACTICAL_PROVENANCE_SCHEMA: Final = "pm-a147-practical-alpaca-provenance/v1"
PRACTICAL_PROVENANCE_SCOPE: Final = (
    "LOCAL_INTEGRITY_AND_REPRODUCIBILITY_ONLY_NOT_PROVIDER_SIGNATURE"
)


@dataclass(frozen=True, slots=True)
class PracticalAlpacaProvenanceManifest:
    """Practical authenticated-acquisition local provenance manifest.

    Uses standard Alpaca Market Data API guarantees (HTTPS/TLS, authenticated
    account credentials, exact request parameters, HTTP 200 status, provider
    X-Request-ID, UTC acquisition timestamp, raw byte length and SHA-256,
    complete pagination and XNYS session coverage, deterministic normalized
    dataset identity and SHA-256, and applicable data-use/retention agreement
    references) without assuming unsupported provider-signed response receipts.
    Local hashes establish reproducibility and integrity, not cryptographic
    provider signatures.
    """

    dataset_identity: str
    normalized_content_sha256: str
    normalized_byte_length: int
    acquired_at_utc: str
    request_descriptors: tuple[A147RequestDescriptor, ...]
    response_receipts: tuple[HistoricalResponseReceipt, ...]
    agreement_references: tuple[WarmupEvidenceReference, ...]
    manifest_identity: str = field(init=False)

    def __post_init__(self) -> None:
        try:
            UUID(self.dataset_identity)
        except (TypeError, ValueError):
            raise ValueError("dataset_identity must be a UUID") from None
        if _HEX64.fullmatch(self.normalized_content_sha256) is None:
            raise ValueError("normalized_content_sha256 must be lowercase SHA-256")
        if (
            type(self.normalized_byte_length) is not int
            or self.normalized_byte_length <= 0
        ):
            raise ValueError("normalized_byte_length must be positive")
        if type(self.acquired_at_utc) is not str or not self.acquired_at_utc.endswith(
            ("Z", "+00:00")
        ):
            raise ValueError("acquired_at_utc must be an ISO-8601 UTC timestamp")
        expected_descriptors = a147_request_descriptors()
        if self.request_descriptors != expected_descriptors:
            raise ValueError("request descriptors differ from frozen 8-ETF scope")
        if len(self.response_receipts) != _REQUEST_COUNT:
            raise ValueError("provenance manifest must bind 8 response receipts")
        for descriptor, receipt in zip(
            expected_descriptors, self.response_receipts, strict=True
        ):
            if type(receipt) is not HistoricalResponseReceipt:
                raise ValueError("response receipt type rejected")
            if (
                receipt.symbol.value != descriptor.symbol
                or receipt.basis is not HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL
                or receipt.request_target != descriptor.target
                or receipt.body_byte_length > 4 * 1024 * 1024
            ):
                raise ValueError("response receipt differs from frozen scope")
        if (
            type(self.agreement_references) is not tuple
            or len(self.agreement_references) != len(WarmupEvidenceKind)
            or any(
                type(item) is not WarmupEvidenceReference
                for item in self.agreement_references
            )
            or {item.kind for item in self.agreement_references}
            != set(WarmupEvidenceKind)
        ):
            raise ValueError(
                "agreement references must cover entitlement, internal research "
                "use, and retention"
            )
        material = self.to_dict(include_identity=False)
        identity = str(uuid5(_NAMESPACE, _canonical_json(material).decode("utf-8")))
        object.__setattr__(self, "manifest_identity", identity)

    def to_dict(self, *, include_identity: bool = True) -> dict[str, object]:
        value: dict[str, object] = {
            "schema": PRACTICAL_PROVENANCE_SCHEMA,
            "provenance_scope": PRACTICAL_PROVENANCE_SCOPE,
            "provider_signature_claimed": False,
            "provider_origin": "https://data.alpaca.markets",
            "transport_security": "HTTPS_STANDARD_CERT_VERIFICATION",
            "acquired_at_utc": self.acquired_at_utc,
            "dataset_identity": self.dataset_identity,
            "normalized_content_sha256": self.normalized_content_sha256,
            "normalized_byte_length": self.normalized_byte_length,
            "date_start": DATA_START.date().isoformat(),
            "date_end_exclusive": DATA_END_EXCLUSIVE.date().isoformat(),
            "sessions_per_symbol": len(expected_session_dates()),
            "universe": list(UNIVERSE),
            "basis": HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL.value,
            "requests": [item.to_dict() for item in self.request_descriptors],
            "response_receipts": [
                _receipt_material(item) for item in self.response_receipts
            ],
            "agreement_references": [
                item.to_dict() for item in self.agreement_references
            ],
            "historical_warmup_pin_preserved": {
                "dataset_identity": "d5aa8ed7-b5cd-53a3-8671-5370f976e8e3",
                "sha256": _WARMUP_SHA256,
            },
            "real_source_eligible": False,
            "operating_approval": False,
        }
        if include_identity:
            value["manifest_identity"] = self.manifest_identity
        return value

    def to_json(self) -> bytes:
        return _canonical_json(self.to_dict())


def write_practical_alpaca_provenance_manifest(
    path: Path, manifest: PracticalAlpacaProvenanceManifest
) -> None:
    """Create one practical provenance manifest once and verify exact readback."""
    if not isinstance(path, Path) or type(manifest) is not (
        PracticalAlpacaProvenanceManifest
    ):
        raise WarmupReplacementError(
            "Path and PracticalAlpacaProvenanceManifest values are required"
        )
    if not path.parent.is_dir() or path.exists() or path.is_symlink():
        raise WarmupReplacementError("manifest destination is not create-only")
    body = manifest.to_json()
    try:
        with path.open("xb") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
    except (FileExistsError, OSError):
        raise WarmupReplacementError("manifest could not be created") from None
    try:
        if path.read_bytes() != body:
            raise WarmupReplacementError("manifest readback mismatch")
    except OSError:
        raise WarmupReplacementError("manifest readback failed") from None


__all__ = [
    "A147VerifiedWarmupPacket",
    "A147RequestDescriptor",
    "A147WarmupManifest",
    "A147WarmupPacket",
    "A147WarmupPacketVerifier",
    "AuthenticatedResponseReceipt",
    "PRACTICAL_PROVENANCE_SCHEMA",
    "PRACTICAL_PROVENANCE_SCOPE",
    "PracticalAlpacaProvenanceManifest",
    "WarmupEvidenceKind",
    "WarmupEvidenceReference",
    "WarmupReadiness",
    "WarmupReplacementError",
    "a147_request_descriptors",
    "a147_warmup_requests",
    "a147_warmup_scope_identity",
    "compose_a147_warmup_packet",
    "write_a147_warmup_manifest",
    "write_practical_alpaca_provenance_manifest",
]
