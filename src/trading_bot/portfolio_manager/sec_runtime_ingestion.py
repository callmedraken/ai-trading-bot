"""Deterministic, source-only SEC financial filing ingestion.

This adapter consumes a caller-verified :class:`SECFinancialStatementReport`
and typed filing metadata.  It never acquires a document, evaluates source
authority, or creates a PM2C fact from an offline report.  Operational
``SourceFact`` creation remains behind the existing B1-R bridge and its
independent qualification records.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING

from trading_bot.portfolio_manager.research_catalog import ResearchCatalog
from trading_bot.portfolio_manager.research_evidence import SourceFact
from trading_bot.portfolio_manager.sec_financial_statements import (
    SEC_FINANCIAL_FIELD_NAMESPACE,
    SEC_FINANCIAL_SUPPORTED_NAMESPACES,
    Dimensions,
    SECFinancialFact,
    SECFinancialField,
    SECFinancialPeriodKind,
    SECFinancialStatementReport,
    SECUnsupportedObservation,
    SECVerifiedSource,
    financial_field_definition,
)

if TYPE_CHECKING:
    from trading_bot.portfolio_manager.sec_financial_evidence import (
        SECBridgedFact,
        SECIndependentSecurityMapping,
        SECOperationalDocumentQualification,
    )

_ACCESSION = re.compile(r"[0-9]{10}-[0-9]{2}-[0-9]{6}\Z")
_CIK = re.compile(r"[0-9]{10}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_FORM = re.compile(r"10-[KQ](?:/A)?\Z")
_DOCUMENT_NAME = re.compile(r"[^/\\\x00]{1,255}\Z")

SEC_RUNTIME_SCHEMA = "sec-runtime-ingestion/v1"
SEC_RUNTIME_OPERATIONAL_BRIDGE_NAMESPACE_REASON = (
    "MODERN_US_GAAP_NAMESPACE_OPERATIONAL_BRIDGE_UNSUPPORTED"
)
SEC_RUNTIME_OPERATIONAL_DIMENSION_REASON = (
    "DIMENSIONAL_FACT_OPERATIONAL_BRIDGE_UNSUPPORTED"
)


class SECRuntimeIngestionError(ValueError):
    """Typed rejection of an offline filing or target selection."""

    def __init__(self, reason_code: str) -> None:
        super().__init__(reason_code)
        self.reason_code = reason_code


def _normalize_utc(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError(f"{name} must be timezone-aware")
    if value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class SECVerifiedFilingMetadata:
    """Typed identity and independently supplied publication metadata.

    ``publication_at`` is deliberately distinct from SEC filing and acceptance
    dates.  A cutoff selection requires this exact-source publication witness;
    filing date alone is not treated as proof of historical public availability.
    """

    issuer_cik: str
    accession: str
    form: str
    filing_date: date
    period_end: date
    document_name: str
    document_sha256: str
    document_length: int
    publication_at: datetime | None = None

    def __post_init__(self) -> None:
        if not _CIK.fullmatch(self.issuer_cik):
            raise ValueError("issuer_cik must be an exact 10-digit CIK")
        if not _ACCESSION.fullmatch(self.accession):
            raise ValueError("accession is invalid")
        if not _FORM.fullmatch(self.form):
            raise ValueError("form must be 10-K, 10-K/A, 10-Q, or 10-Q/A")
        if type(self.filing_date) is not date or type(self.period_end) is not date:
            raise TypeError("filing_date and period_end must be dates")
        if not _DOCUMENT_NAME.fullmatch(self.document_name):
            raise ValueError("document_name must be a basename")
        if not _SHA256.fullmatch(self.document_sha256):
            raise ValueError("document_sha256 must be lowercase SHA-256")
        if type(self.document_length) is not int or self.document_length <= 0:
            raise ValueError("document_length must be positive")
        if self.publication_at is not None:
            object.__setattr__(
                self,
                "publication_at",
                _normalize_utc(self.publication_at, "publication_at"),
            )


@dataclass(frozen=True, slots=True)
class SECVerifiedFiling:
    """One report whose source identity is bound to typed filing metadata."""

    metadata: SECVerifiedFilingMetadata
    report: SECFinancialStatementReport

    def __post_init__(self) -> None:
        if type(self.metadata) is not SECVerifiedFilingMetadata:
            raise TypeError("metadata must be SECVerifiedFilingMetadata")
        if type(self.report) is not SECFinancialStatementReport:
            raise TypeError("report must be SECFinancialStatementReport")
        source = self.report.source
        expected = self.metadata
        if (
            source.issuer_cik,
            source.accession,
            source.document_name,
            source.sha256,
            source.length,
        ) != (
            expected.issuer_cik,
            expected.accession,
            expected.document_name,
            expected.document_sha256,
            expected.document_length,
        ):
            raise SECRuntimeIngestionError("FILING_SOURCE_IDENTITY_MISMATCH")


@dataclass(frozen=True, slots=True)
class SECFinancialTarget:
    """One exact field/grain request; no period or concept inference is done."""

    field: SECFinancialField
    period_start: date | None
    period_end: date
    dimensions: Dimensions = ()
    expected_namespace: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.field, SECFinancialField):
            raise TypeError("field must be SECFinancialField")
        if type(self.period_end) is not date or (
            self.period_start is not None and type(self.period_start) is not date
        ):
            raise TypeError("target period bounds must be dates")
        if self.period_start is not None and self.period_start > self.period_end:
            raise ValueError("target period_start cannot follow period_end")
        if self.expected_namespace is not None and (
            self.expected_namespace not in SEC_FINANCIAL_SUPPORTED_NAMESPACES
        ):
            raise ValueError("expected_namespace is unsupported")
        definition = financial_field_definition(
            self.field,
            namespace=self.expected_namespace or SEC_FINANCIAL_FIELD_NAMESPACE,
        )
        expected_duration = definition.period_kind is SECFinancialPeriodKind.DURATION
        if expected_duration != (self.period_start is not None):
            raise ValueError("target period kind does not match the field")
        object.__setattr__(self, "dimensions", tuple(self.dimensions))


@dataclass(frozen=True, slots=True)
class SECFinancialLineage:
    """Exact source lineage carried beside every normalized target."""

    fact_fingerprint: str
    source: SECVerifiedSource
    source_fact_id: str | None
    namespace: str
    concept: str
    context_id: str
    period_kind: SECFinancialPeriodKind
    period_start: date | None
    period_end: date
    unit_id: str
    dimensions: Dimensions


@dataclass(frozen=True, slots=True)
class SECNormalizedFinancialTarget:
    """One target result; the original fact is never reduced to a scalar."""

    target: SECFinancialTarget
    fact: SECFinancialFact
    lineage: SECFinancialLineage

    def __post_init__(self) -> None:
        if type(self.fact) is not SECFinancialFact:
            raise TypeError("fact must be SECFinancialFact")
        if self.fact.source != self.lineage.source:
            raise ValueError("lineage source mismatch")
        from trading_bot.portfolio_manager.sec_financial_evidence import (
            sec_financial_fact_fingerprint,
        )

        if self.lineage.fact_fingerprint != sec_financial_fact_fingerprint(self.fact):
            raise ValueError("lineage fingerprint mismatch")


@dataclass(frozen=True, slots=True)
class SECFinancialIngestion:
    """Successful, offline-only normalization of one verified filing."""

    filing: SECVerifiedFiling
    cutoff: datetime
    targets: tuple[SECNormalizedFinancialTarget, ...]

    def __post_init__(self) -> None:
        if type(self.filing) is not SECVerifiedFiling:
            raise TypeError("filing must be SECVerifiedFiling")
        object.__setattr__(self, "cutoff", _normalize_utc(self.cutoff, "cutoff"))
        normalized = tuple(self.targets)
        if not normalized:
            raise ValueError("at least one target is required")
        keys = [
            (
                item.target.field,
                item.target.period_start,
                item.target.period_end,
                item.target.dimensions,
                item.target.expected_namespace,
            )
            for item in normalized
        ]
        if len(set(keys)) != len(keys):
            raise SECRuntimeIngestionError("DUPLICATE_FINANCIAL_TARGET")
        object.__setattr__(self, "targets", normalized)

    @property
    def facts(self) -> tuple[SECFinancialFact, ...]:
        return tuple(item.fact for item in self.targets)

    @property
    def fact_fingerprints(self) -> tuple[str, ...]:
        return tuple(item.lineage.fact_fingerprint for item in self.targets)


@dataclass(frozen=True, slots=True)
class SECOperationalFinancialBatch:
    """Bridged facts, produced only from an independently qualified B1-R input."""

    ingestion: SECFinancialIngestion
    bridged: tuple[SECBridgedFact, ...]

    def __post_init__(self) -> None:
        if len(self.bridged) != len(self.ingestion.targets):
            raise ValueError("bridged target count mismatch")
        for normalized, bridged in zip(
            self.ingestion.targets, self.bridged, strict=True
        ):
            if bridged.original_fact != normalized.fact:
                raise SECRuntimeIngestionError("BRIDGED_FACT_LINEAGE_MISMATCH")

    @property
    def source_facts(self) -> tuple[SourceFact, ...]:
        return tuple(item.source_fact for item in self.bridged)


def _filing_sort_key(candidate: SECVerifiedFiling) -> tuple[object, ...]:
    publication_at = candidate.metadata.publication_at
    if publication_at is None:
        raise SECRuntimeIngestionError("FILING_PUBLICATION_WITNESS_REQUIRED")
    return (
        publication_at,
        candidate.metadata.filing_date,
        candidate.metadata.accession,
        candidate.metadata.document_name,
        candidate.metadata.document_sha256,
    )


def select_verified_sec_filing(
    candidates: tuple[SECVerifiedFiling, ...],
    *,
    issuer_cik: str,
    form: str,
    period_end: date,
    cutoff: datetime,
) -> SECVerifiedFiling:
    """Select exactly one independently published filing visible at ``cutoff``."""

    if not candidates:
        raise SECRuntimeIngestionError("NO_FILING_CANDIDATES")
    if not _CIK.fullmatch(issuer_cik):
        raise SECRuntimeIngestionError("ISSUER_CIK_INVALID")
    if not _FORM.fullmatch(form):
        raise SECRuntimeIngestionError("FILING_FORM_INVALID")
    if type(period_end) is not date:
        raise TypeError("period_end must be a date")
    cutoff = _normalize_utc(cutoff, "cutoff")
    typed = tuple(candidates)
    if any(type(item) is not SECVerifiedFiling for item in typed):
        raise TypeError("candidates must contain SECVerifiedFiling values")
    eligible = tuple(
        item
        for item in typed
        if (
            item.metadata.issuer_cik == issuer_cik
            and item.metadata.form == form
            and item.metadata.period_end == period_end
            and item.metadata.publication_at is not None
            and item.metadata.publication_at <= cutoff
        )
    )
    if not eligible:
        matching = tuple(
            item
            for item in typed
            if (
                item.metadata.issuer_cik == issuer_cik
                and item.metadata.form == form
                and item.metadata.period_end == period_end
            )
        )
        if matching and any(item.metadata.publication_at is None for item in matching):
            raise SECRuntimeIngestionError("FILING_PUBLICATION_WITNESS_REQUIRED")
        raise SECRuntimeIngestionError("FILING_NOT_AVAILABLE_AT_CUTOFF")
    if len(eligible) != 1:
        raise SECRuntimeIngestionError("FILING_SELECTION_AMBIGUOUS")
    return eligible[0]


def _unsupported_for_target(
    report: SECFinancialStatementReport,
    target: SECFinancialTarget,
) -> tuple[SECUnsupportedObservation, ...]:
    selected: list[SECUnsupportedObservation] = []
    for item in report.unsupported_observations:
        if item.field is not target.field:
            continue
        if (
            target.expected_namespace is not None
            and item.namespace != target.expected_namespace
        ):
            continue
        fact = item.fact
        period_start = fact.period_start if fact is not None else item.period_start
        period_end = fact.period_end if fact is not None else item.period_end
        dimensions = fact.dimensions if fact is not None else item.dimensions
        if (
            period_start == target.period_start
            and period_end == target.period_end
            and dimensions == target.dimensions
        ):
            selected.append(item)
    return tuple(selected)


def _select_exact_fact(
    report: SECFinancialStatementReport,
    target: SECFinancialTarget,
) -> SECFinancialFact:
    result = report.field_result(target.field)
    candidates = tuple(
        fact
        for fact in result.facts
        if (
            fact.period_start == target.period_start
            and fact.period_end == target.period_end
            and fact.dimensions == target.dimensions
            and (
                target.expected_namespace is None
                or fact.namespace == target.expected_namespace
            )
        )
    )
    unsupported = _unsupported_for_target(report, target)
    if unsupported:
        raise SECRuntimeIngestionError("TARGET_HAS_UNSUPPORTED_OBSERVATION")
    if not candidates:
        raise SECRuntimeIngestionError("TARGET_FACT_MISSING")
    if len(candidates) != 1:
        raise SECRuntimeIngestionError("TARGET_FACT_AMBIGUOUS")
    fact = candidates[0]
    if fact.is_nil or fact.signed_decimal_value is None:
        raise SECRuntimeIngestionError("TARGET_FACT_UNAVAILABLE")
    return fact


def _lineage(fact: SECFinancialFact) -> SECFinancialLineage:
    from trading_bot.portfolio_manager.sec_financial_evidence import (
        sec_financial_fact_fingerprint,
    )

    return SECFinancialLineage(
        fact_fingerprint=sec_financial_fact_fingerprint(fact),
        source=fact.source,
        source_fact_id=fact.source_fact_id,
        namespace=fact.namespace,
        concept=fact.concept,
        context_id=fact.context_id,
        period_kind=fact.period_kind,
        period_start=fact.period_start,
        period_end=fact.period_end,
        unit_id=fact.unit_id,
        dimensions=fact.dimensions,
    )


def ingest_verified_sec_filing(
    candidates: tuple[SECVerifiedFiling, ...],
    *,
    issuer_cik: str,
    form: str,
    period_end: date,
    cutoff: datetime,
    targets: tuple[SECFinancialTarget, ...],
) -> SECFinancialIngestion:
    """Normalize multiple exact targets from one offline verified filing.

    Every target is selected independently.  A missing, unsupported, nil, or
    duplicate fact rejects the whole batch; no nearby period, concept,
    namespace, dimension, or accounting basis is substituted.
    """

    requested = tuple(targets)
    if not requested:
        raise SECRuntimeIngestionError("NO_FINANCIAL_TARGETS")
    filing = select_verified_sec_filing(
        candidates,
        issuer_cik=issuer_cik,
        form=form,
        period_end=period_end,
        cutoff=cutoff,
    )
    normalized: list[SECNormalizedFinancialTarget] = []
    for target in requested:
        if target.period_end != filing.metadata.period_end:
            raise SECRuntimeIngestionError("TARGET_PERIOD_NOT_FILING_PERIOD")
        fact = _select_exact_fact(filing.report, target)
        normalized.append(SECNormalizedFinancialTarget(target, fact, _lineage(fact)))
    return SECFinancialIngestion(filing, cutoff, tuple(normalized))


def operational_bridge_limitations(
    ingestion: SECFinancialIngestion,
) -> tuple[str, ...]:
    """Return reasons an offline batch cannot cross the existing B1-R bridge."""

    reasons: list[str] = []
    if any(
        item.fact.namespace != SEC_FINANCIAL_FIELD_NAMESPACE
        for item in ingestion.targets
    ):
        reasons.append(SEC_RUNTIME_OPERATIONAL_BRIDGE_NAMESPACE_REASON)
    if any(item.fact.dimensions for item in ingestion.targets):
        reasons.append(SEC_RUNTIME_OPERATIONAL_DIMENSION_REASON)
    if ingestion.filing.metadata.form not in {"10-K", "10-K/A"}:
        reasons.append("OPERATIONAL_BRIDGE_ANNUAL_10K_REQUIRED")
    return tuple(dict.fromkeys(reasons))


def bridge_verified_sec_targets(
    raw_response: bytes,
    *,
    ingestion: SECFinancialIngestion,
    qualification: SECOperationalDocumentQualification,
    security_mapping: SECIndependentSecurityMapping,
    catalog: ResearchCatalog,
) -> SECOperationalFinancialBatch:
    """Bridge an already qualified B1-R response for all exact targets.

    This function performs no acquisition or authority work.  It is a thin
    multi-target wrapper around ``bridge_sec_financial_fact`` and therefore
    retains its independent mapping, catalog, response, receipt, and fact
    verification requirements.  Modern namespaces and dimensional facts are
    intentionally rejected before crossing the operational boundary.
    """

    from trading_bot.portfolio_manager.sec_financial_evidence import (
        SECIndependentSecurityMapping as _SECIndependentSecurityMapping,
    )
    from trading_bot.portfolio_manager.sec_financial_evidence import (
        SECOperationalDocumentQualification as _SECOperationalDocumentQualification,
    )
    from trading_bot.portfolio_manager.sec_financial_evidence import (
        bridge_sec_financial_fact,
        sec_financial_catalog_entries,
    )

    if type(ingestion) is not SECFinancialIngestion:
        raise TypeError("ingestion must be SECFinancialIngestion")
    if type(qualification) is not _SECOperationalDocumentQualification:
        raise TypeError("qualification must be SECOperationalDocumentQualification")
    if type(security_mapping) is not _SECIndependentSecurityMapping:
        raise TypeError("security_mapping must be SECIndependentSecurityMapping")
    if type(catalog) is not ResearchCatalog:
        raise TypeError("catalog must be ResearchCatalog")
    limitations = operational_bridge_limitations(ingestion)
    if limitations:
        raise SECRuntimeIngestionError(limitations[0])
    metadata = ingestion.filing.metadata
    plan = qualification.plan
    if (
        plan.issuer_cik != metadata.issuer_cik
        or plan.accession != metadata.accession
        or plan.filing_form != metadata.form
        or plan.document_name != metadata.document_name
        or plan.period_end != metadata.period_end
    ):
        raise SECRuntimeIngestionError("QUALIFICATION_FILING_IDENTITY_MISMATCH")
    if qualification.publication_at != metadata.publication_at:
        raise SECRuntimeIngestionError("QUALIFICATION_PUBLICATION_METADATA_MISMATCH")
    # Materialize the canonical catalog tuple before crossing the existing
    # bridge.  The bridge remains the owner of exact key/basis validation.
    sec_financial_catalog_entries(catalog.version)
    bridged: list[SECBridgedFact] = []
    for item in ingestion.targets:
        bridged.append(
            bridge_sec_financial_fact(
                raw_response,
                qualification=qualification,
                security_mapping=security_mapping,
                catalog=catalog,
                field=item.target.field,
                period_start=item.target.period_start,
                period_end=item.target.period_end,
            )
        )
    return SECOperationalFinancialBatch(ingestion, tuple(bridged))


__all__ = [
    "SEC_RUNTIME_SCHEMA",
    "SEC_RUNTIME_OPERATIONAL_BRIDGE_NAMESPACE_REASON",
    "SEC_RUNTIME_OPERATIONAL_DIMENSION_REASON",
    "SECFinancialIngestion",
    "SECFinancialLineage",
    "SECFinancialTarget",
    "SECNormalizedFinancialTarget",
    "SECOperationalFinancialBatch",
    "SECRuntimeIngestionError",
    "SECVerifiedFiling",
    "SECVerifiedFilingMetadata",
    "bridge_verified_sec_targets",
    "ingest_verified_sec_filing",
    "operational_bridge_limitations",
    "select_verified_sec_filing",
]
