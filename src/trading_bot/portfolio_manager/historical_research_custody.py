"""PM-PAR6 historical-bars custody and immutable manifest contracts.

The manifest stores nonsecret receipts and semantic scope only.  It never
stores provider response bodies, credentials, or a claim that bars qualify a
total-return NAV.  A manifest can therefore describe a synthetic fixture or a
future OPEN observation without silently admitting either one.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID, uuid5

from trading_bot.experiments.historical_research_sessions import (
    AUTHORITY_DIGEST,
    AUTHORITY_IDENTITY,
)
from trading_bot.portfolio_manager.historical_research import (
    ENDPOINT,
    FEED,
    REQUEST_COUNT,
    SESSION_COUNT,
    TIMEFRAME,
    UNIVERSE,
    HistoricalBarsBundle,
    HistoricalBarsRequest,
    HistoricalPriceBasis,
    HistoricalResearchError,
    HistoricalResponseReceipt,
    build_alpaca_request,
)

CUSTODY_SCHEMA = "pm-par6-historical-research-custody/v1"
CUSTODY_IDENTITY_VERSION = "pm-par6-historical-research-custody-identity/v1"
CUSTODY_NAMESPACE = UUID("f99b696e-9fd4-54bc-87cb-dc066b79ad3a")
QUALIFICATION_SYNTHETIC_ONLY = "SYNTHETIC_ONLY"
RIGHTS_OPEN_UNQUALIFIED = "OPEN_UNQUALIFIED"
RETENTION_UNSPECIFIED = "RETENTION_UNSPECIFIED"
CORRECTION_CAPTURE_TIME_REVISED = "CAPTURE_TIME_REVISED_NO_PIT_VINTAGE"
LISTING_FIXED_UNIVERSE = "FIXED_EIGHT_SYMBOL_ETF_UNIVERSE"
ACTION_SCOPE_NONE = "NO_CORPORATE_ACTIONS_ADMITTED"
SOURCE_VERSION = "PM-PAR6-HISTORICAL-RESEARCH-V1"
CORPORATE_ACTION_FOLLOW_UP_SCHEMA = "pm-par6-corporate-action-follow-up/v1"
CORPORATE_ACTION_ENDPOINT = "GET /v1/corporate-actions"
CORPORATE_ACTION_TERMS_VERSION = "OWNER_DOCUMENTARY_REQUIRED"
CORPORATE_ACTION_COMPLETENESS = "ALL_SYMBOLS_ALL_PAGES_REQUIRED"
CORPORATE_ACTION_START = "2016-01-01"
CORPORATE_ACTION_END_EXCLUSIVE = "2024-01-01"
CORPORATE_ACTION_REQUEST_COUNT = len(UNIVERSE)
CORPORATE_ACTION_MAX_PAGES_PER_SYMBOL = 1
CORPORATE_ACTION_MAX_PAGE_BYTES = 4 * 1024 * 1024
CORPORATE_ACTION_MAX_TOTAL_BYTES = 32 * 1024 * 1024
_HEX40 = re.compile(r"^[0-9a-f]{40}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_TEXT = re.compile(r"^[A-Z0-9][A-Z0-9._:/-]{0,127}$")


class HistoricalResearchCustodyError(HistoricalResearchError):
    """Closed PM-PAR6 custody or manifest failure."""


@dataclass(frozen=True, slots=True)
class CorporateActionFollowUpContract:
    """An unqualified, no-request contract for a future action sidecar.

    This replaces the retired SPY-only acquisition shape with a bounded
    eight-symbol scope.  It is documentary custody, not an observation or
    permission to call the provider; a future owner gate must bind terms,
    source version, and complete pages before any action data is admitted.
    """

    schema: str = CORPORATE_ACTION_FOLLOW_UP_SCHEMA
    endpoint: str = CORPORATE_ACTION_ENDPOINT
    source_version: str = SOURCE_VERSION
    symbols: tuple[str, ...] = UNIVERSE
    start: str = CORPORATE_ACTION_START
    end_exclusive: str = CORPORATE_ACTION_END_EXCLUSIVE
    max_requests: int = CORPORATE_ACTION_REQUEST_COUNT
    max_pages_per_symbol: int = CORPORATE_ACTION_MAX_PAGES_PER_SYMBOL
    max_page_bytes: int = CORPORATE_ACTION_MAX_PAGE_BYTES
    max_total_bytes: int = CORPORATE_ACTION_MAX_TOTAL_BYTES
    rights_status: str = RIGHTS_OPEN_UNQUALIFIED
    terms_version: str = CORPORATE_ACTION_TERMS_VERSION
    completeness: str = CORPORATE_ACTION_COMPLETENESS

    def __post_init__(self) -> None:
        expected = (
            (self.schema, CORPORATE_ACTION_FOLLOW_UP_SCHEMA, "schema"),
            (self.endpoint, CORPORATE_ACTION_ENDPOINT, "endpoint"),
            (self.source_version, SOURCE_VERSION, "source_version"),
            (self.symbols, UNIVERSE, "symbols"),
            (self.start, CORPORATE_ACTION_START, "start"),
            (self.end_exclusive, CORPORATE_ACTION_END_EXCLUSIVE, "end_exclusive"),
            (self.max_requests, CORPORATE_ACTION_REQUEST_COUNT, "max_requests"),
            (
                self.max_pages_per_symbol,
                CORPORATE_ACTION_MAX_PAGES_PER_SYMBOL,
                "max_pages_per_symbol",
            ),
            (self.max_page_bytes, CORPORATE_ACTION_MAX_PAGE_BYTES, "max_page_bytes"),
            (
                self.max_total_bytes,
                CORPORATE_ACTION_MAX_TOTAL_BYTES,
                "max_total_bytes",
            ),
            (self.rights_status, RIGHTS_OPEN_UNQUALIFIED, "rights_status"),
            (self.terms_version, CORPORATE_ACTION_TERMS_VERSION, "terms_version"),
            (self.completeness, CORPORATE_ACTION_COMPLETENESS, "completeness"),
        )
        for actual, frozen, name in expected:
            if actual != frozen:
                raise HistoricalResearchCustodyError(
                    f"corporate-action {name} is not frozen"
                )
        if not (
            type(self.symbols) is tuple
            and all(type(symbol) is str for symbol in self.symbols)
            and self.symbols
            and self.max_requests > 0
            and self.max_pages_per_symbol > 0
            and self.max_page_bytes > 0
            and self.max_total_bytes >= self.max_page_bytes
        ):
            raise HistoricalResearchCustodyError(
                "corporate-action bounds are invalid"
            )

    def to_dict(self) -> dict[str, object]:
        """Return deterministic nonsecret owner-gate terms."""

        return {
            "schema": self.schema,
            "endpoint": self.endpoint,
            "source_version": self.source_version,
            "symbols": list(self.symbols),
            "start": self.start,
            "end_exclusive": self.end_exclusive,
            "max_requests": self.max_requests,
            "max_pages_per_symbol": self.max_pages_per_symbol,
            "max_page_bytes": self.max_page_bytes,
            "max_total_bytes": self.max_total_bytes,
            "rights_status": self.rights_status,
            "terms_version": self.terms_version,
            "completeness": self.completeness,
        }


def _canonical_json(value: object) -> bytes:
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError):
        raise HistoricalResearchCustodyError("manifest is not canonical JSON") from None


def _pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise HistoricalResearchCustodyError("manifest contains duplicate fields")
        result[key] = value
    return result


def _text(value: object, name: str) -> str:
    if type(value) is not str or _TEXT.fullmatch(value) is None:
        raise HistoricalResearchCustodyError(f"{name} is not bounded canonical text")
    return value


def _git(value: object, name: str) -> str:
    if type(value) is not str or _HEX40.fullmatch(value) is None:
        raise HistoricalResearchCustodyError(f"{name} must be an exact Git identity")
    return value


def _uuid(value: object, name: str) -> str:
    if type(value) is not str or _UUID.fullmatch(value) is None:
        raise HistoricalResearchCustodyError(f"{name} must be a canonical UUID")
    try:
        if str(UUID(value)) != value:
            raise ValueError
    except ValueError:
        raise HistoricalResearchCustodyError(
            f"{name} must be a canonical UUID"
        ) from None
    return value


def _digest(value: object, name: str) -> str:
    if type(value) is not str or _HEX64.fullmatch(value) is None:
        raise HistoricalResearchCustodyError(f"{name} must be a SHA-256 digest")
    return value


@dataclass(frozen=True, slots=True)
class HistoricalResearchManifest:
    """A complete nonsecret custody record for one composed bundle."""

    source_head: str
    source_tree: str
    source_version: str
    bundle_identity: str
    signal_dataset_identity: str
    execution_dataset_identity: str
    receipt_material: tuple[HistoricalResponseReceipt, ...]
    rights_status: str
    rights_version: str
    retention_scope: str
    correction_scope: str
    listing_scope: str
    action_scope: str
    qualification: str = QUALIFICATION_SYNTHETIC_ONLY
    manifest_identity: str = field(init=False)

    def __post_init__(self) -> None:
        _git(self.source_head, "source_head")
        _git(self.source_tree, "source_tree")
        _text(self.source_version, "source_version")
        if self.source_version != SOURCE_VERSION:
            raise HistoricalResearchCustodyError(
                "source version is not the frozen PM-PAR6 version"
            )
        _uuid(self.bundle_identity, "bundle_identity")
        _uuid(self.signal_dataset_identity, "signal_dataset_identity")
        _uuid(self.execution_dataset_identity, "execution_dataset_identity")
        values = (
            (self.rights_status, "rights_status"),
            (self.rights_version, "rights_version"),
            (self.retention_scope, "retention_scope"),
            (self.correction_scope, "correction_scope"),
            (self.listing_scope, "listing_scope"),
            (self.action_scope, "action_scope"),
            (self.qualification, "qualification"),
        )
        for value, name in values:
            _text(value, name)
        if self.rights_status != RIGHTS_OPEN_UNQUALIFIED:
            raise HistoricalResearchCustodyError(
                "only explicitly unqualified OPEN rights may be represented"
            )
        if self.qualification != QUALIFICATION_SYNTHETIC_ONLY:
            raise HistoricalResearchCustodyError(
                "PM-PAR6 C1 manifests remain synthetic-only"
            )
        if self.correction_scope != CORRECTION_CAPTURE_TIME_REVISED:
            raise HistoricalResearchCustodyError("correction scope is not frozen")
        if self.listing_scope != LISTING_FIXED_UNIVERSE:
            raise HistoricalResearchCustodyError("listing scope is not frozen")
        if self.action_scope != ACTION_SCOPE_NONE:
            raise HistoricalResearchCustodyError("corporate-action scope is not frozen")
        receipts = tuple(self.receipt_material)
        if len(receipts) != REQUEST_COUNT:
            raise HistoricalResearchCustodyError("manifest must contain 16 receipts")
        if any(type(item) is not HistoricalResponseReceipt for item in receipts):
            raise HistoricalResearchCustodyError("receipt material must be typed")
        expected = tuple(
            (basis, symbol)
            for basis in HistoricalPriceBasis
            for symbol in UNIVERSE
        )
        actual = tuple((item.basis, item.symbol.value) for item in receipts)
        if actual != expected:
            raise HistoricalResearchCustodyError("receipt order or scope is invalid")
        for item in receipts:
            expected_target = build_alpaca_request(
                HistoricalBarsRequest(item.symbol, item.basis)
            ).target
            if item.request_target != expected_target:
                raise HistoricalResearchCustodyError(
                    "receipt request descriptor drifted"
                )
            if not 0 < item.body_byte_length <= 4 * 1024 * 1024:
                raise HistoricalResearchCustodyError("receipt page length is invalid")
        object.__setattr__(self, "receipt_material", receipts)
        material = self.to_dict(include_identity=False)
        identity = str(
            uuid5(CUSTODY_NAMESPACE, _canonical_json(material).decode("utf-8"))
        )
        object.__setattr__(self, "manifest_identity", identity)

    @classmethod
    def from_bundle(
        cls,
        bundle: HistoricalBarsBundle,
        *,
        source_head: str,
        source_tree: str,
        rights_version: str,
        retention_scope: str = RETENTION_UNSPECIFIED,
        correction_scope: str = CORRECTION_CAPTURE_TIME_REVISED,
        listing_scope: str = LISTING_FIXED_UNIVERSE,
        action_scope: str = ACTION_SCOPE_NONE,
    ) -> HistoricalResearchManifest:
        """Build a synthetic-only manifest from a complete in-memory bundle."""

        if type(bundle) is not HistoricalBarsBundle:
            raise HistoricalResearchCustodyError("bundle must be HistoricalBarsBundle")
        return cls(
            source_head,
            source_tree,
            SOURCE_VERSION,
            bundle.identity,
            bundle.signal.identity,
            bundle.execution.identity,
            bundle.receipts,
            RIGHTS_OPEN_UNQUALIFIED,
            rights_version,
            retention_scope,
            correction_scope,
            listing_scope,
            action_scope,
        )

    def to_dict(self, *, include_identity: bool = True) -> dict[str, object]:
        value: dict[str, object] = {
            "schema": CUSTODY_SCHEMA,
            "identity_version": CUSTODY_IDENTITY_VERSION,
            "source_head": self.source_head,
            "source_tree": self.source_tree,
            "source_version": self.source_version,
            "bundle_identity": self.bundle_identity,
            "signal_dataset_identity": self.signal_dataset_identity,
            "execution_dataset_identity": self.execution_dataset_identity,
            "provider": "alpaca-market-data",
            "provider_adapter_version": 1,
            "endpoint": ENDPOINT,
            "timeframe": TIMEFRAME,
            "feed": FEED,
            "currency": "USD",
            "asof": "-",
            "sort": "asc",
            "universe": list(UNIVERSE),
            "calendar": AUTHORITY_IDENTITY,
            "calendar_digest": AUTHORITY_DIGEST,
            "session_count_per_symbol": SESSION_COUNT,
            "request_count": REQUEST_COUNT,
            "rights_status": self.rights_status,
            "rights_version": self.rights_version,
            "retention_scope": self.retention_scope,
            "correction_scope": self.correction_scope,
            "listing_scope": self.listing_scope,
            "action_scope": self.action_scope,
            "qualification": self.qualification,
            "receipts": [
                {
                    "basis": item.basis.value,
                    "symbol": item.symbol.value,
                    "request_target": item.request_target,
                    "status": item.status,
                    "request_id": item.request_id,
                    "media_type": item.media_type,
                    "body_sha256": item.body_sha256,
                    "body_byte_length": item.body_byte_length,
                }
                for item in self.receipt_material
            ],
        }
        if include_identity:
            value["manifest_identity"] = self.manifest_identity
        return value

    def to_json(self) -> bytes:
        return _canonical_json(self.to_dict())


def write_manifest(path: Path, manifest: HistoricalResearchManifest) -> None:
    """Create one manifest once and verify its exact readback."""

    if not isinstance(path, Path) or type(manifest) is not HistoricalResearchManifest:
        raise HistoricalResearchCustodyError("Path and manifest values are required")
    if not path.parent.is_dir() or path.exists() or path.is_symlink():
        raise HistoricalResearchCustodyError("manifest destination is not create-only")
    body = manifest.to_json()
    try:
        with path.open("xb") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
    except (FileExistsError, OSError):
        raise HistoricalResearchCustodyError("manifest could not be created") from None
    try:
        if path.read_bytes() != body:
            raise HistoricalResearchCustodyError("manifest readback mismatch")
    except OSError:
        raise HistoricalResearchCustodyError("manifest readback failed") from None


__all__ = [
    "ACTION_SCOPE_NONE",
    "CORPORATE_ACTION_COMPLETENESS",
    "CORPORATE_ACTION_ENDPOINT",
    "CORPORATE_ACTION_END_EXCLUSIVE",
    "CORPORATE_ACTION_FOLLOW_UP_SCHEMA",
    "CORPORATE_ACTION_MAX_PAGE_BYTES",
    "CORPORATE_ACTION_MAX_PAGES_PER_SYMBOL",
    "CORPORATE_ACTION_MAX_TOTAL_BYTES",
    "CORPORATE_ACTION_REQUEST_COUNT",
    "CORPORATE_ACTION_START",
    "CORPORATE_ACTION_TERMS_VERSION",
    "CORRECTION_CAPTURE_TIME_REVISED",
    "CUSTODY_SCHEMA",
    "CorporateActionFollowUpContract",
    "HistoricalResearchCustodyError",
    "HistoricalResearchManifest",
    "LISTING_FIXED_UNIVERSE",
    "QUALIFICATION_SYNTHETIC_ONLY",
    "RETENTION_UNSPECIFIED",
    "RIGHTS_OPEN_UNQUALIFIED",
    "SOURCE_VERSION",
    "write_manifest",
]
