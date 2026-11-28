"""Verified document evidence for SEC generated XBRL acquisition.

This module is the B1-A document-level successor bridge.  It preserves the
frozen B1-R/B1-N interfaces and creates PM2C source facts only after the
persisted acquisition and separate owner review records have been loaded and
checked.  The eventual document loader is intentionally offline: it reads
custody files and never calls SEC, a broker, or any other provider.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from uuid import UUID

from trading_bot.domain import Symbol
from trading_bot.domain._validation import normalize_utc
from trading_bot.portfolio_manager.research_catalog import (
    CatalogEntry,
    EntryKind,
    EvidenceBasis,
    PeriodSpec,
    ResearchCatalog,
    ScopeSpec,
    ValueKind,
    ValueSpec,
    WindowSpec,
    research_identity,
)
from trading_bot.portfolio_manager.research_evidence import (
    AvailabilityStatus,
    EvidenceGraph,
    EvidenceOutcome,
    EvidenceSubject,
    EvidenceTimeframe,
    EvidenceTimeframeKind,
    SnapshotMode,
    SourceFact,
)
from trading_bot.portfolio_manager.research_snapshot import (
    MembershipBinding,
    ResearchSnapshot,
    SnapshotSlotRequest,
)
from trading_bot.portfolio_manager.sec_document_acquisition import (
    SECDocumentAcquisitionOutcome,
    SECDocumentAcquisitionPlan,
    SECDocumentAcquisitionResult,
    validate_sec_document_effect_authorization_record_bytes,
    verify_sec_filing_index,
)
from trading_bot.portfolio_manager.sec_financial_statements import (
    SEC_FINANCIAL_SUPPORTED_NAMESPACES,
    SECFinancialFact,
    SECFinancialField,
    SECFinancialFieldStatus,
    SECFinancialPeriodKind,
    extract_sec_financial_statement_bytes,
    financial_field_definition,
    select_fact,
)
from trading_bot.portfolio_manager.sec_native_observation import (
    SECSourceAdmission,
    validate_sec_source_admission_record_bytes,
)

_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}\Z")
_ACQUISITION_SCHEMA = "arch152-pm2d-b1-a-sec-document-acquisition/v1"
_MAPPING_SCHEMA = "arch152-pm2d-b1-a-sec-security-mapping/v1"
_FACTS_SCHEMA = "arch152-pm2d-b1-a-sec-document-fact-review/v1"


class SECDocumentEvidenceError(ValueError):
    """Persisted acquisition or independently reviewed evidence is invalid."""


class SECDocumentMode(StrEnum):
    """Source mode persisted into every record and catalog basis."""

    SYNTHETIC = "SYNTHETIC"
    OPERATIONAL = "OPERATIONAL"


class SECFinancialGrain(StrEnum):
    """Exact XBRL fiscal grain; quarter and YTD are never interchangeable."""

    ANNUAL = "ANNUAL"
    DISCRETE_QUARTER = "DISCRETE_QUARTER"
    CUMULATIVE_YTD = "CUMULATIVE_YTD"
    INSTANT = "INSTANT"


@dataclass(frozen=True, slots=True)
class SECFinancialFactRequest:
    """A reviewed field, taxonomy, fiscal anchor, and exact XBRL context grain."""

    field: SECFinancialField
    namespace: str
    filing_form: str
    grain: SECFinancialGrain
    fiscal_year: int
    fiscal_year_start: date
    period_start: date | None
    period_end: date
    fiscal_quarter: int | None = None
    dimensions: tuple[tuple[tuple[str, str], tuple[str, str]], ...] = ()
    expected_context_id: str | None = None
    expected_fingerprint: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.field, SECFinancialField):
            raise TypeError("field must be SECFinancialField")
        if not isinstance(self.namespace, str) or self.namespace not in (
            SEC_FINANCIAL_SUPPORTED_NAMESPACES
        ):
            raise ValueError("namespace is not an explicitly supported US GAAP version")
        if not isinstance(self.grain, SECFinancialGrain):
            raise TypeError("grain must be SECFinancialGrain")
        if type(self.fiscal_year) is not int or not 1900 <= self.fiscal_year <= 2200:
            raise ValueError("fiscal_year must be a bounded four-digit year")
        if type(self.period_end) is not date:
            raise TypeError("period_end must be a date")
        if self.period_start is not None and type(self.period_start) is not date:
            raise TypeError("period_start must be a date or None")
        definition = financial_field_definition(self.field, namespace=self.namespace)
        if self.filing_form not in {"10-K", "10-Q"}:
            raise ValueError("filing_form must be the exact reviewed 10-K or 10-Q")
        if self.filing_form == "10-K" and self.fiscal_year != self.period_end.year:
            raise ValueError("annual fiscal year must match the exact period-end year")
        if type(self.fiscal_year_start) is not date:
            raise TypeError("fiscal_year_start must be a date")
        if self.fiscal_year_start > self.period_end:
            raise ValueError("fiscal year start cannot follow the fact period end")
        is_instant = definition.period_kind is SECFinancialPeriodKind.INSTANT
        if is_instant != (self.grain is SECFinancialGrain.INSTANT):
            raise ValueError("instant fields require INSTANT grain and vice versa")
        if is_instant:
            if self.period_start is not None or self.fiscal_quarter is not None:
                raise ValueError(
                    "instant fact cannot carry a duration start or quarter"
                )
        else:
            if self.period_start is None or self.period_start >= self.period_end:
                raise ValueError("duration fact requires an ordered exact date span")
            days = (self.period_end - self.period_start).days
            if self.grain is SECFinancialGrain.ANNUAL:
                if (
                    self.filing_form != "10-K"
                    or self.fiscal_quarter is not None
                    or self.period_start != self.fiscal_year_start
                    or not 330 <= days <= 400
                ):
                    raise ValueError("annual grain requires an exact annual span")
            elif self.grain is SECFinancialGrain.DISCRETE_QUARTER:
                if (
                    self.filing_form != "10-Q"
                    or self.fiscal_quarter not in (1, 2, 3)
                    or not 70 <= days <= 110
                ):
                    raise ValueError("discrete quarter requires a fiscal quarter span")
            elif self.grain is SECFinancialGrain.CUMULATIVE_YTD:
                expected_span = {
                    1: (70, 110),
                    2: (140, 230),
                    3: (210, 330),
                }.get(self.fiscal_quarter)
                if (
                    self.filing_form != "10-Q"
                    or self.fiscal_quarter not in (1, 2, 3)
                    or self.period_start != self.fiscal_year_start
                    or expected_span is None
                    or not expected_span[0] <= days <= expected_span[1]
                ):
                    raise ValueError("cumulative YTD requires a Q1-Q3 fiscal span")
        if (
            is_instant
            and self.filing_form == "10-K"
            and self.period_end < self.fiscal_year_start
        ):
            raise ValueError("annual instant fact precedes its fiscal year start")
        dimensions = tuple(self.dimensions)
        if any(
            not isinstance(item, tuple)
            or len(item) != 2
            or any(
                not isinstance(qname, tuple)
                or len(qname) != 2
                or any(not isinstance(part, str) or not part for part in qname)
                for qname in item
            )
            for item in dimensions
        ):
            raise ValueError("dimensions must be ordered expanded QName pairs")
        if dimensions:
            raise ValueError(
                "B1-A PM2C financial source facts are consolidated and dimension-free"
            )
        object.__setattr__(self, "dimensions", dimensions)
        if self.expected_context_id is not None and (
            not isinstance(self.expected_context_id, str)
            or not _TOKEN.fullmatch(self.expected_context_id)
        ):
            raise ValueError("expected_context_id must be a bounded token")
        if self.expected_fingerprint is not None:
            try:
                parsed = UUID(self.expected_fingerprint)
            except (TypeError, ValueError, AttributeError) as error:
                raise ValueError(
                    "expected_fingerprint must be a canonical UUID"
                ) from error
            if str(parsed) != self.expected_fingerprint:
                raise ValueError("expected_fingerprint must be a canonical UUID")

    @property
    def catalog_key(self) -> str:
        """Stable field/grain/taxonomy key, independent of filing dates."""

        taxonomy = self.namespace.rsplit("/", 1)[-1].replace("-", "_")
        return (
            f"raw.fiscal.sec.{taxonomy}.{self.grain.value.lower()}.{self.field.value}"
        )


@dataclass(frozen=True, slots=True)
class SECTrustedRecordAnchor:
    """A separately sourced owner digest anchor for one persisted JSON record.

    `expected_sha256` must come from a trusted owner/configuration channel,
    separate from the acquisition bundle. The loader still reads and hashes
    the actual record bytes; a digest-shaped string without matching record
    bytes is never evidence.
    """

    record_path: Path
    expected_sha256: str

    def __post_init__(self) -> None:
        if not isinstance(self.record_path, Path):
            raise TypeError("record_path must be pathlib.Path")
        if not isinstance(self.expected_sha256, str) or not _SHA256.fullmatch(
            self.expected_sha256
        ):
            raise ValueError("expected_sha256 must be lowercase SHA-256")


@dataclass(frozen=True, slots=True)
class SECDocumentTrustAnchors:
    """Independent anchors required to admit one verified document snapshot."""

    fact_review: SECTrustedRecordAnchor
    effect_authorization: SECTrustedRecordAnchor | None = None
    security_mapping: SECTrustedRecordAnchor | None = None

    def __post_init__(self) -> None:
        if type(self.fact_review) is not SECTrustedRecordAnchor:
            raise TypeError("fact_review must be a SECTrustedRecordAnchor")
        for name in ("effect_authorization", "security_mapping"):
            value = getattr(self, name)
            if value is not None and type(value) is not SECTrustedRecordAnchor:
                raise TypeError(f"{name} must be a SECTrustedRecordAnchor or None")
        paths = tuple(
            anchor.record_path
            for anchor in (
                self.fact_review,
                self.effect_authorization,
                self.security_mapping,
            )
            if anchor is not None
        )
        if len(set(paths)) != len(paths):
            raise ValueError("trusted record anchors must identify distinct files")


@dataclass(frozen=True, slots=True)
class SECVerifiedDocumentFact:
    """A PM2C fact retaining the exact parsed XBRL fact and source custody."""

    source_fact: SourceFact
    original_fact: SECFinancialFact
    request: SECFinancialFactRequest
    mode: SECDocumentMode
    receipt_at: datetime
    verified_at: datetime
    instance_sha256: str
    index_sha256: str
    attempt_id: str
    review_record_sha256: str
    security_mapping_sha256: str | None

    def __post_init__(self) -> None:
        if type(self.source_fact) is not SourceFact:
            raise TypeError("source_fact must be exact SourceFact")
        if type(self.original_fact) is not SECFinancialFact:
            raise TypeError("original_fact must be exact SECFinancialFact")
        if type(self.request) is not SECFinancialFactRequest:
            raise TypeError("request must be SECFinancialFactRequest")
        if not isinstance(self.mode, SECDocumentMode):
            raise TypeError("mode must be SECDocumentMode")
        object.__setattr__(
            self, "receipt_at", normalize_utc(self.receipt_at, "receipt_at")
        )
        object.__setattr__(
            self, "verified_at", normalize_utc(self.verified_at, "verified_at")
        )
        if self.verified_at < self.receipt_at:
            raise ValueError("verification cannot precede trusted local receipt")
        for name in ("instance_sha256", "index_sha256", "review_record_sha256"):
            value = getattr(self, name)
            if not isinstance(value, str) or not _SHA256.fullmatch(value):
                raise ValueError(f"{name} must be lowercase SHA-256")
        if not isinstance(self.attempt_id, str) or not _TOKEN.fullmatch(
            self.attempt_id
        ):
            raise ValueError("attempt_id must be a bounded token")
        if self.mode is SECDocumentMode.OPERATIONAL:
            if self.security_mapping_sha256 is None or not _SHA256.fullmatch(
                self.security_mapping_sha256
            ):
                raise ValueError(
                    "operational evidence requires an anchored mapping record"
                )
        elif self.security_mapping_sha256 is not None:
            raise ValueError("synthetic evidence cannot carry an operational mapping")


@dataclass(frozen=True, slots=True)
class SECAdmittedDocumentSnapshot:
    """Loader-produced exact facts alongside their admitted PM2C snapshot."""

    mode: SECDocumentMode
    facts: tuple[SECVerifiedDocumentFact, ...]
    snapshot: ResearchSnapshot

    def __post_init__(self) -> None:
        if not isinstance(self.mode, SECDocumentMode):
            raise TypeError("mode must be SECDocumentMode")
        facts = tuple(self.facts)
        if not facts or not all(
            type(item) is SECVerifiedDocumentFact for item in facts
        ):
            raise TypeError("facts must contain loader-produced document facts")
        if any(item.mode is not self.mode for item in facts):
            raise ValueError("snapshot result cannot mix source modes")
        if type(self.snapshot) is not ResearchSnapshot:
            raise TypeError("snapshot must be exact PM2C ResearchSnapshot")
        object.__setattr__(self, "facts", facts)


def sec_document_catalog_entries(
    catalog_version: str,
    requests: tuple[SECFinancialFactRequest, ...],
    *,
    mode: SECDocumentMode,
) -> tuple[CatalogEntry, ...]:
    """Build exact PM2C RAW entries for reviewed fact and grain pairs."""

    if not isinstance(catalog_version, str) or not catalog_version.strip():
        raise ValueError("catalog_version must be nonblank")
    if not isinstance(mode, SECDocumentMode):
        raise TypeError("mode must be SECDocumentMode")
    items = tuple(requests)
    if not items or not all(type(item) is SECFinancialFactRequest for item in items):
        raise TypeError("requests must contain SECFinancialFactRequest values")
    unique: dict[str, CatalogEntry] = {}
    for request in items:
        definition = financial_field_definition(
            request.field, namespace=request.namespace
        )
        taxonomy = request.namespace.rsplit("/", 1)[-1]
        unit = "USD/share" if definition.unit.denominator is not None else "USD"
        if request.catalog_key in unique:
            continue
        grain_spec = {
            SECFinancialGrain.ANNUAL: ("annual_fiscal_period", "exact_10k_duration"),
            SECFinancialGrain.DISCRETE_QUARTER: (
                "quarter_fiscal_period",
                "exact_discrete_10q_duration",
            ),
            SECFinancialGrain.CUMULATIVE_YTD: (
                "cumulative_ytd_fiscal_period",
                "exact_cumulative_ytd_10q_duration",
            ),
            SECFinancialGrain.INSTANT: (
                "fiscal_instant",
                "exact_balance_sheet_instant",
            ),
        }[request.grain]
        unique[request.catalog_key] = CatalogEntry(
            catalog_version=catalog_version,
            key=request.catalog_key,
            version="1",
            family="sec_fundamental_document",
            kind=EntryKind.RAW,
            value_spec=ValueSpec(ValueKind.DECIMAL, unit=unit, currency="USD"),
            scope=ScopeSpec("security"),
            period_basis=PeriodSpec(
                grain_spec[0], relation=grain_spec[1], anchor="period_end"
            ),
            window=WindowSpec("one_exact_sec_filing_document"),
            basis=EvidenceBasis(
                calendar="SEC_FISCAL",
                data_basis=(
                    "SEC_GENERATED_EXTRACTED_XBRL"
                    if mode is SECDocumentMode.OPERATIONAL
                    else "SEC_SYNTHETIC_FIXTURE"
                ),
                reporting_basis=f"US_GAAP_{taxonomy}_{definition.concept}",
            ),
            availability_rules=(
                "verified_request_receipt_required",
                "operational_snapshot_cutoff_required",
            ),
            domain_rules=(
                "exact_taxonomy_concept_only",
                "exact_reviewed_period_grain",
                "consolidated_dimensions_are_explicit",
                "signed_decimal_preserved",
                "no_implicit_accounting_conversion",
            ),
        )
    return tuple(unique.values())


def _catalog_entry(
    catalog: ResearchCatalog,
    request: SECFinancialFactRequest,
    mode: SECDocumentMode,
) -> CatalogEntry:
    try:
        registered = catalog.lookup(request.catalog_key, "1")
    except KeyError as error:
        raise SECDocumentEvidenceError("SEC_DOCUMENT_CATALOG_ENTRY_MISSING") from error
    expected = next(
        (
            item
            for item in sec_document_catalog_entries(
                catalog.version, (request,), mode=mode
            )
            if item.key == request.catalog_key
        ),
        None,
    )
    if (
        expected is None
        or registered != expected
        or registered.entry_id != expected.entry_id
    ):
        raise SECDocumentEvidenceError("SEC_DOCUMENT_CATALOG_ENTRY_MISMATCH")
    return registered


def sec_document_fact_fingerprint(fact: SECFinancialFact) -> str:
    """Return versioned UUID5 identity for one exact original XBRL fact.

    This is the document route's independent source-fact identity. It binds
    the exact document bytes and full context without importing or replaying
    the frozen B1-R observation plan.
    """

    if type(fact) is not SECFinancialFact:
        raise TypeError("fact must be the exact SECFinancialFact type")
    source = fact.source
    return str(
        research_identity(
            "sec-financial-original-fact-v1",
            fact.field.value,
            source.sha256,
            source.length,
            source.accession,
            source.document_name,
            source.issuer_cik,
            fact.namespace,
            fact.concept,
            fact.source_fact_id,
            fact.context_id,
            fact.period_kind.value,
            fact.period_start.isoformat() if fact.period_start is not None else None,
            fact.period_end.isoformat(),
            fact.unit_id,
            fact.unit.numerator,
            fact.unit.denominator,
            fact.signed_decimal_value,
            fact.decimals,
            fact.precision,
            fact.dimensions,
            fact.is_nil,
        )
    )


def _validate_grain(request: SECFinancialFactRequest, fact: SECFinancialFact) -> None:
    if (
        fact.field is not request.field
        or fact.namespace != request.namespace
        or fact.dimensions != request.dimensions
        or fact.period_end != request.period_end
        or fact.period_start != request.period_start
    ):
        raise SECDocumentEvidenceError("SEC_DOCUMENT_FACT_SCOPE_MISMATCH")
    if (
        request.expected_context_id is not None
        and fact.context_id != request.expected_context_id
    ):
        raise SECDocumentEvidenceError("SEC_DOCUMENT_CONTEXT_ID_MISMATCH")
    definition = financial_field_definition(request.field, namespace=request.namespace)
    if fact.concept != definition.concept or fact.unit != definition.unit:
        raise SECDocumentEvidenceError("SEC_DOCUMENT_CONCEPT_OR_UNIT_MISMATCH")
    if fact.period_kind is not definition.period_kind or fact.is_nil:
        raise SECDocumentEvidenceError("SEC_DOCUMENT_PERIOD_OR_NIL_FACT")
    if (
        not isinstance(fact.signed_decimal_value, Decimal)
        or not fact.signed_decimal_value.is_finite()
    ):
        raise SECDocumentEvidenceError("SEC_DOCUMENT_NONFINITE_OR_NIL_VALUE")


def _source_timeframe(request: SECFinancialFactRequest) -> EvidenceTimeframe:
    end = datetime.combine(request.period_end, time.min, UTC)
    if request.grain is SECFinancialGrain.INSTANT:
        return EvidenceTimeframe(EvidenceTimeframeKind.INSTANT, end)
    assert request.period_start is not None
    start = datetime.combine(request.period_start, time.min, UTC)
    return EvidenceTimeframe(EvidenceTimeframeKind.PERIOD, start, end)


def _make_source_fact(
    *,
    request: SECFinancialFactRequest,
    fact: SECFinancialFact,
    catalog: ResearchCatalog,
    subject: EvidenceSubject,
    mode: SECDocumentMode,
    receipt_at: datetime,
    verified_at: datetime,
    attempt_id: str,
    index_sha256: str,
    review_sha256: str,
    mapping_sha256: str | None,
) -> SECVerifiedDocumentFact:
    entry = _catalog_entry(catalog, request, mode)
    fingerprint = sec_document_fact_fingerprint(fact)
    if (
        request.expected_fingerprint is not None
        and fingerprint != request.expected_fingerprint
    ):
        raise SECDocumentEvidenceError("SEC_DOCUMENT_FACT_FINGERPRINT_MISMATCH")
    receipt = normalize_utc(receipt_at, "receipt_at")
    verification = normalize_utc(verified_at, "verified_at")
    if verification < receipt:
        raise SECDocumentEvidenceError("SEC_DOCUMENT_VERIFICATION_PRECEDES_RECEIPT")
    source_version = (
        f"SEC_EDGAR:{fact.source.accession}:{fact.source.document_name}:"
        f"{fact.source.sha256}"
    )
    observed = max(receipt, verification)
    source_record_id = str(
        research_identity(
            "sec-document-financial-record-v1",
            attempt_id,
            fingerprint,
            request.grain.value,
            request.fiscal_year,
            request.fiscal_quarter,
            receipt,
            verification,
            index_sha256,
            review_sha256,
            mapping_sha256,
            mode.value,
        )
    )
    source_fact = SourceFact(
        entry=entry,
        subject=subject,
        source_identity=(
            "SEC_EDGAR_GENERATED_XBRL"
            if mode is SECDocumentMode.OPERATIONAL
            else "SEC_SYNTHETIC_DOCUMENT_FIXTURE"
        ),
        source_version=source_version,
        outcome=EvidenceOutcome(
            AvailabilityStatus.AVAILABLE,
            fact.signed_decimal_value,
        ),
        timeframe=_source_timeframe(request),
        available_at=receipt,
        observed_at=observed,
        effective_at=datetime.combine(request.period_end, time.min, UTC),
        source_record_id=source_record_id,
        source_content_digest=fact.source.sha256,
        receipt_annotation="TRUSTED_LOCAL_RECEIPT_IS_EARLIEST_OPERATIONAL_AVAILABILITY",
    )
    return SECVerifiedDocumentFact(
        source_fact=source_fact,
        original_fact=fact,
        request=request,
        mode=mode,
        receipt_at=receipt,
        verified_at=verification,
        instance_sha256=fact.source.sha256,
        index_sha256=index_sha256,
        attempt_id=attempt_id,
        review_record_sha256=review_sha256,
        security_mapping_sha256=mapping_sha256,
    )


def _admit_loaded_sec_document_snapshot(
    *,
    catalog: ResearchCatalog,
    graph: EvidenceGraph,
    membership: MembershipBinding,
    verified_facts: tuple[SECVerifiedDocumentFact, ...],
    decision_cutoff: datetime,
) -> ResearchSnapshot:
    """Admit exact verified facts through the existing PM2C graph and snapshot."""

    if type(catalog) is not ResearchCatalog or type(graph) is not EvidenceGraph:
        raise TypeError("catalog and graph must use the exact PM2C types")
    if graph.catalog != catalog or graph.catalog.catalog_id != catalog.catalog_id:
        raise SECDocumentEvidenceError("PM2C_GRAPH_CATALOG_IDENTITY_MISMATCH")
    if type(membership) is not MembershipBinding:
        raise TypeError("membership must be MembershipBinding")
    try:
        membership_entry = catalog.lookup(
            membership.entry.key, membership.entry.version
        )
    except KeyError as error:
        raise SECDocumentEvidenceError("PM2C_MEMBERSHIP_ENTRY_MISSING") from error
    if membership_entry != membership.entry:
        raise SECDocumentEvidenceError("PM2C_MEMBERSHIP_CATALOG_ENTRY_MISMATCH")
    verified = tuple(verified_facts)
    if not verified or not all(
        type(item) is SECVerifiedDocumentFact for item in verified
    ):
        raise TypeError("verified_facts must contain SECVerifiedDocumentFact values")
    fact_ids = {item.source_fact.evidence_id for item in verified}
    graph_fact_ids = {
        node.evidence_id for node in graph.nodes if type(node) is SourceFact
    }
    if not fact_ids.issubset(graph_fact_ids):
        raise SECDocumentEvidenceError("VERIFIED_FACTS_NOT_IN_EXACT_PM2C_GRAPH")
    if len({item.mode for item in verified}) != 1:
        raise SECDocumentEvidenceError("MIXED_SYNTHETIC_AND_OPERATIONAL_EVIDENCE")
    if any(
        item.source_fact != graph.node_for(item.source_fact.evidence_id)
        for item in verified
    ):
        raise SECDocumentEvidenceError("VERIFIED_FACT_GRAPH_NODE_MISMATCH")
    cutoff = normalize_utc(decision_cutoff, "decision_cutoff")
    if any(item.receipt_at > cutoff for item in verified):
        raise SECDocumentEvidenceError("SNAPSHOT_CUTOFF_PRECEDES_DOCUMENT_RECEIPT")
    requests = tuple(
        SnapshotSlotRequest(
            entry=item.source_fact.entry,
            subject=item.source_fact.subject,
            evidence_id=item.source_fact.evidence_id,
        )
        for item in verified
    )
    return ResearchSnapshot(
        graph=graph,
        decision_cutoff=cutoff,
        mode=SnapshotMode.OPERATIONAL,
        universe=membership.members,
        membership=membership,
        slot_requests=requests,
    )


def admit_sec_document_snapshot(
    *,
    acquisition: SECDocumentAcquisitionResult,
    plan: SECDocumentAcquisitionPlan,
    trust_anchors: SECDocumentTrustAnchors,
    catalog: ResearchCatalog,
    membership_graph: EvidenceGraph,
    membership: MembershipBinding,
    decision_cutoff: datetime,
    synthetic_subject: EvidenceSubject | None = None,
) -> SECAdmittedDocumentSnapshot:
    """Read, verify, re-extract, and admit exact custody bytes via PM2C.

    This is the only public snapshot entry. Callers provide locators and
    independently anchored record paths, never a caller-created PM2C source
    fact or a wrapper that can mint one. Acquisition response bytes, receipts,
    terminals, index verification, review facts, mapping, and authority records
    are reopened and checked on every call.
    """

    verified = _load_sec_document_facts(
        acquisition=acquisition,
        plan=plan,
        trust_anchors=trust_anchors,
        catalog=catalog,
        synthetic_subject=synthetic_subject,
    )
    if type(membership_graph) is not EvidenceGraph:
        raise TypeError("membership_graph must be exact EvidenceGraph")
    if membership_graph.catalog != catalog:
        raise SECDocumentEvidenceError("PM2C_MEMBERSHIP_CATALOG_IDENTITY_MISMATCH")
    if type(membership) is not MembershipBinding:
        raise TypeError("membership must be MembershipBinding")
    combined = EvidenceGraph(
        catalog,
        (*membership_graph.nodes, *(item.source_fact for item in verified)),
    )
    snapshot = _admit_loaded_sec_document_snapshot(
        catalog=catalog,
        graph=combined,
        membership=membership,
        verified_facts=verified,
        decision_cutoff=decision_cutoff,
    )
    return SECAdmittedDocumentSnapshot(verified[0].mode, verified, snapshot)


def _load_sec_document_facts(
    *,
    acquisition: SECDocumentAcquisitionResult,
    plan: SECDocumentAcquisitionPlan,
    trust_anchors: SECDocumentTrustAnchors,
    catalog: ResearchCatalog,
    synthetic_subject: EvidenceSubject | None,
) -> tuple[SECVerifiedDocumentFact, ...]:
    if type(acquisition) is not SECDocumentAcquisitionResult:
        raise TypeError("acquisition must be exact SECDocumentAcquisitionResult")
    if type(plan) is not SECDocumentAcquisitionPlan:
        raise TypeError("plan must be exact SECDocumentAcquisitionPlan")
    if type(trust_anchors) is not SECDocumentTrustAnchors:
        raise TypeError("trust_anchors must be exact SECDocumentTrustAnchors")
    if type(catalog) is not ResearchCatalog:
        raise TypeError("catalog must be exact ResearchCatalog")
    if (
        acquisition.outcome
        is not SECDocumentAcquisitionOutcome.DOCUMENTS_ACQUIRED_FOR_REVIEW
    ):
        raise SECDocumentEvidenceError("DOCUMENT_ACQUISITION_NOT_COMPLETE")
    if (
        acquisition.reason_code
        != "EXACT_INDEX_ROW_AND_SEC_GENERATED_INSTANCE_CUSTODIED"
        or acquisition.source_fact_created
        or acquisition.public_availability_witness != "UNPROVEN"
        or acquisition.security_identity_witness != "UNPROVEN"
    ):
        raise SECDocumentEvidenceError("ACQUISITION_RESULT_AUTHORITY_MISMATCH")
    if acquisition.mode == "FAKE":
        mode = SECDocumentMode.SYNTHETIC
        if synthetic_subject is None or type(synthetic_subject) is not EvidenceSubject:
            raise SECDocumentEvidenceError("SYNTHETIC_SUBJECT_REQUIRED")
        if trust_anchors.security_mapping is not None:
            raise SECDocumentEvidenceError(
                "SYNTHETIC_MAPPING_MUST_NOT_CLAIM_REAL_IDENTITY"
            )
    elif acquisition.mode == "REAL":
        mode = SECDocumentMode.OPERATIONAL
        if synthetic_subject is not None:
            raise SECDocumentEvidenceError(
                "OPERATIONAL_EVIDENCE_CANNOT_USE_SYNTHETIC_SUBJECT"
            )
        if (
            trust_anchors.effect_authorization is None
            or trust_anchors.security_mapping is None
        ):
            raise SECDocumentEvidenceError(
                "OPERATIONAL_EFFECT_AUTHORIZATION_AND_SECURITY_MAPPING_ANCHORS_REQUIRED"
            )
    else:
        raise SECDocumentEvidenceError("ACQUISITION_MODE_UNRECOGNIZED")
    if (
        acquisition.plan_id != plan.plan_id
        or acquisition.attempt_id != plan.attempt_id
        or acquisition.expected_source_head != plan.expected_source_head
        or acquisition.expected_source_tree != plan.expected_source_tree
        or acquisition.issuer_cik != plan.issuer_cik
        or acquisition.accession != plan.accession
        or acquisition.filing_form != plan.filing_form
        or acquisition.index_url != plan.index_url
        or acquisition.original_document_name != plan.original_document_name
        or acquisition.original_document_sequence != plan.original_document_sequence
        or acquisition.original_document_type != plan.original_document_type
        or acquisition.original_document_url != plan.original_document_url
        or acquisition.instance_document_name != plan.instance_document_name
        or acquisition.instance_document_sequence != plan.instance_document_sequence
        or acquisition.instance_document_type != plan.instance_document_type
        or acquisition.instance_document_url != plan.instance_document_url
        or acquisition.instance_artifact_kind != "SEC_GENERATED_EXTRACTED_XBRL_INSTANCE"
        or acquisition.counters.source_facts_created != 0
    ):
        raise SECDocumentEvidenceError("ACQUISITION_RESULT_PLAN_IDENTITY_MISMATCH")
    root = Path(acquisition.attempt_root)
    if not root.is_absolute() or root.name != str(plan.attempt_id):
        raise SECDocumentEvidenceError("ATTEMPT_ROOT_IDENTITY_MISMATCH")
    if Path(acquisition.evidence_root) != root.parent:
        raise SECDocumentEvidenceError("EVIDENCE_ROOT_IDENTITY_MISMATCH")
    _reject_reparse_path(root)
    try:
        resolved_root = root.resolve(strict=True)
    except OSError:
        raise SECDocumentEvidenceError("ATTEMPT_ROOT_MISSING") from None
    if mode is SECDocumentMode.OPERATIONAL and (
        Path(os.path.abspath(acquisition.evidence_root))
        != Path(os.path.abspath(plan.evidence_root))
    ):
        raise SECDocumentEvidenceError("OPERATIONAL_CUSTODY_ROOT_NOT_CANONICAL")

    expected_files = (
        "plan.json",
        "authorities/source-admission.json",
        "authorities/effect-authorization.json",
        "manifest-verification.json",
        "terminal.json",
        "requests/01-index/intent.json",
        "requests/01-index/raw.bin",
        "requests/01-index/receipt.json",
        "requests/01-index/terminal.json",
        "requests/02-instance/intent.json",
        "requests/02-instance/raw.bin",
        "requests/02-instance/receipt.json",
        "requests/02-instance/terminal.json",
    )
    actual_files = _bundle_files(resolved_root)
    if actual_files != set(expected_files):
        raise SECDocumentEvidenceError("CUSTODY_FILE_SET_INCOMPLETE_OR_EXTRA")
    contents: dict[str, bytes] = {}
    digests: dict[str, str] = {}
    for relative in expected_files:
        limit = 8_000_000 if relative.endswith("raw.bin") else 128_000
        raw = _read_bundle_file(resolved_root, relative, limit=limit)
        contents[relative] = raw
        digests[relative] = hashlib.sha256(raw).hexdigest()

    plan_record = _json_record(contents["plan.json"], "PLAN_RECORD_INVALID")
    expected_plan_record = {**plan.to_manifest(), "mode": acquisition.mode}
    if plan_record != expected_plan_record:
        raise SECDocumentEvidenceError(
            "PERSISTED_PLAN_BYTES_DO_NOT_MATCH_REVIEWED_PLAN"
        )
    if (
        plan_record.get("schema")
        != "arch152-pm2d-b1-a-sec-document-acquisition-plan/v1"
        or plan_record.get("plan_id") != plan.plan_id
        or plan_record.get("attempt_id") != str(plan.attempt_id)
    ):
        raise SECDocumentEvidenceError("PERSISTED_PLAN_IDENTITY_MISMATCH")
    if len(acquisition.requests) != 2:
        raise SECDocumentEvidenceError("ACQUISITION_REQUEST_SET_INCOMPLETE")
    _verify_result_request_locators(acquisition, resolved_root, digests)

    source_admission_raw = contents["authorities/source-admission.json"]
    effect_authorization_raw = contents["authorities/effect-authorization.json"]
    source_admission_digest = digests["authorities/source-admission.json"]
    authorization_digest = digests["authorities/effect-authorization.json"]
    source_admission: SECSourceAdmission | None = None
    if mode is SECDocumentMode.OPERATIONAL:
        try:
            source_admission = validate_sec_source_admission_record_bytes(
                source_admission_raw, plan
            )
        except (TypeError, ValueError) as error:
            raise SECDocumentEvidenceError(
                "SOURCE_ADMISSION_BYTES_NOT_AUTHENTICATED"
            ) from error
        if source_admission.evidence_sha256 != source_admission_digest:
            raise SECDocumentEvidenceError("SOURCE_ADMISSION_DIGEST_MISMATCH")
        assert trust_anchors.effect_authorization is not None
        _, anchored_auth_digest = _read_anchored_json(
            trust_anchors.effect_authorization, resolved_root
        )
        if anchored_auth_digest != authorization_digest:
            raise SECDocumentEvidenceError(
                "PERSISTED_EFFECT_AUTHORIZATION_DIFFERS_FROM_OWNER_ANCHOR"
            )

    index_intent = _json_record(
        contents["requests/01-index/intent.json"], "INDEX_INTENT_RECORD_INVALID"
    )
    instance_intent = _json_record(
        contents["requests/02-instance/intent.json"], "INSTANCE_INTENT_RECORD_INVALID"
    )
    index_raw = contents["requests/01-index/raw.bin"]
    instance_raw = contents["requests/02-instance/raw.bin"]
    index_receipt_record = _json_record(
        contents["requests/01-index/receipt.json"], "INDEX_RECEIPT_RECORD_INVALID"
    )
    instance_receipt_record = _json_record(
        contents["requests/02-instance/receipt.json"],
        "INSTANCE_RECEIPT_RECORD_INVALID",
    )
    index_terminal = _json_record(
        contents["requests/01-index/terminal.json"], "INDEX_TERMINAL_RECORD_INVALID"
    )
    instance_terminal = _json_record(
        contents["requests/02-instance/terminal.json"],
        "INSTANCE_TERMINAL_RECORD_INVALID",
    )
    index_receipt = _verify_request(
        plan,
        mode=acquisition.mode,
        ordinal=1,
        label="index",
        endpoint=plan.index_url,
        intent=index_intent,
        raw=index_raw,
        receipt=index_receipt_record,
        terminal=index_terminal,
        max_bytes=plan.max_index_bytes,
        expected_total_response_bytes=len(index_raw),
        manifest_digest=digests["manifest-verification.json"],
    )
    instance_receipt = _verify_request(
        plan,
        mode=acquisition.mode,
        ordinal=2,
        label="instance",
        endpoint=plan.instance_document_url,
        intent=instance_intent,
        raw=instance_raw,
        receipt=instance_receipt_record,
        terminal=instance_terminal,
        max_bytes=plan.max_instance_bytes,
        expected_total_response_bytes=len(index_raw) + len(instance_raw),
        manifest_digest=digests["manifest-verification.json"],
    )
    if (
        index_receipt > instance_receipt
        or index_receipt.date() < plan.filing_date
        or instance_receipt.date() < plan.filing_date
        or _parse_timestamp(instance_intent.get("durable_intent_recorded_at"))
        < index_receipt
    ):
        raise SECDocumentEvidenceError("REQUEST_RECEIPT_CHRONOLOGY_INVALID")
    if mode is SECDocumentMode.OPERATIONAL:
        assert source_admission is not None
        try:
            authorization = validate_sec_document_effect_authorization_record_bytes(
                effect_authorization_raw,
                plan,
                source_admission,
                instance_receipt,
                evidence_path=str(
                    resolved_root / "authorities/effect-authorization.json"
                ),
            )
        except (TypeError, ValueError) as error:
            raise SECDocumentEvidenceError(
                "EFFECT_AUTHORIZATION_BYTES_NOT_AUTHENTICATED"
            ) from error
        for intent_record in (index_intent, instance_intent):
            intent_at = _parse_timestamp(
                intent_record.get("durable_intent_recorded_at")
            )
            if not authorization.issued_at <= intent_at <= authorization.expires_at:
                raise SECDocumentEvidenceError(
                    "REQUEST_INTENT_OUTSIDE_AUTHORIZATION_WINDOW"
                )
        if instance_receipt > authorization.expires_at:
            raise SECDocumentEvidenceError("REQUEST_RECEIPT_AFTER_AUTHORIZATION_EXPIRY")
    manifest_record = _json_record(
        contents["manifest-verification.json"], "MANIFEST_VERIFICATION_RECORD_INVALID"
    )
    try:
        recomputed_manifest = verify_sec_filing_index(index_raw, plan)
    except (TypeError, ValueError) as error:
        raise SECDocumentEvidenceError("INDEX_MANIFEST_REPARSE_FAILED") from error
    manifest_verified_at = _parse_timestamp(manifest_record.get("manifest_verified_at"))
    manifest_identity = {
        key: value
        for key, value in manifest_record.items()
        if key != "manifest_verified_at"
    }
    if manifest_identity != recomputed_manifest:
        raise SECDocumentEvidenceError("INDEX_MANIFEST_BYTES_OR_BINDING_MISMATCH")
    manifest_digest = digests["manifest-verification.json"]
    if (
        acquisition.manifest_verification_sha256 != manifest_digest
        or index_terminal.get("manifest_verification_sha256") != manifest_digest
        or instance_terminal.get("manifest_verification_sha256") != manifest_digest
    ):
        raise SECDocumentEvidenceError("MANIFEST_VERIFICATION_DIGEST_MISMATCH")
    if (
        not index_receipt
        <= manifest_verified_at
        <= _parse_timestamp(instance_intent.get("durable_intent_recorded_at"))
    ):
        raise SECDocumentEvidenceError("MANIFEST_VERIFICATION_CHRONOLOGY_INVALID")
    if (
        len(instance_raw) != plan.instance_document_size_bytes
        or len(instance_raw) > plan.max_instance_bytes
    ):
        raise SECDocumentEvidenceError("GENERATED_INSTANCE_LENGTH_MISMATCH")

    root_terminal = _json_record(
        contents["terminal.json"], "ROOT_TERMINAL_RECORD_INVALID"
    )
    _verify_root_terminal(
        root_terminal,
        acquisition,
        plan,
        digests,
        index_raw=index_raw,
        instance_raw=instance_raw,
        manifest_digest=manifest_digest,
    )

    review_record, review_digest = _read_anchored_json(
        trust_anchors.fact_review, resolved_root
    )
    mapping_record: dict[str, object] | None = None
    mapping_digest: str | None = None
    if mode is SECDocumentMode.OPERATIONAL:
        assert trust_anchors.security_mapping is not None
        mapping_record, mapping_digest = _read_anchored_json(
            trust_anchors.security_mapping, resolved_root
        )
        subject, mapping_verified_at = _parse_security_mapping(
            mapping_record, plan.issuer_cik
        )
    else:
        assert synthetic_subject is not None
        subject = synthetic_subject
        mapping_verified_at = None
        if (
            subject.issuer_id != f"CIK:{plan.issuer_cik}"
            or subject.portfolio_account_id is not None
            or subject.portfolio_snapshot_id is not None
        ):
            raise SECDocumentEvidenceError("SYNTHETIC_SUBJECT_IDENTITY_MISMATCH")
    fact_review = _parse_fact_review(
        review_record,
        expected_mode=mode,
        plan=plan,
        catalog=catalog,
        custodied_digests=digests,
        manifest_digest=manifest_digest,
        mapping_digest=mapping_digest,
    )
    if fact_review.verified_at < instance_receipt:
        raise SECDocumentEvidenceError("FACT_VERIFICATION_PRECEDES_RECEIPT")
    if mode is SECDocumentMode.OPERATIONAL and mapping_verified_at is None:
        raise SECDocumentEvidenceError("TRUSTED_VERIFICATION_CHRONOLOGY_INVALID")

    try:
        report = extract_sec_financial_statement_bytes(
            instance_raw,
            expected_sha256=digests["requests/02-instance/raw.bin"],
            expected_length=len(instance_raw),
            accession=plan.accession,
            document_name=plan.instance_document_name,
            expected_cik=plan.issuer_cik,
            expected_us_gaap_namespace=fact_review.requests[0].namespace,
        )
    except (TypeError, ValueError) as error:
        raise SECDocumentEvidenceError(
            "SEC_DOCUMENT_FINANCIAL_EXTRACTION_FAILED"
        ) from error
    if (
        report.source.sha256 != digests["requests/02-instance/raw.bin"]
        or report.source.length != len(instance_raw)
        or report.source.accession != plan.accession
        or report.source.document_name != plan.instance_document_name
        or report.source.issuer_cik != plan.issuer_cik
    ):
        raise SECDocumentEvidenceError("SEC_DOCUMENT_SOURCE_IDENTITY_MISMATCH")
    if (
        catalog.version != fact_review.catalog_version
        or str(catalog.catalog_id) != fact_review.catalog_id
    ):
        raise SECDocumentEvidenceError("REVIEWED_PM2C_CATALOG_IDENTITY_MISMATCH")
    reviewed_facts: list[SECVerifiedDocumentFact] = []
    for request in fact_review.requests:
        if (
            request.filing_form != plan.filing_form
            or request.period_end != plan.period_end
            or request.expected_fingerprint is None
        ):
            raise SECDocumentEvidenceError("FACT_REVIEW_OUTSIDE_EXACT_FILING_SCOPE")
        _catalog_entry(catalog, request, mode)
        selected = select_fact(
            report,
            request.field,
            period_start=request.period_start,
            period_end=request.period_end,
            dimensions=request.dimensions,
        )
        if selected.status is not SECFinancialFieldStatus.AVAILABLE:
            raise SECDocumentEvidenceError(
                f"EXACT_FACT_SELECTION_{selected.status.name}"
            )
        matching = tuple(
            fact
            for fact in selected.facts
            if sec_document_fact_fingerprint(fact) == request.expected_fingerprint
        )
        if len(matching) != 1:
            raise SECDocumentEvidenceError("EXACT_REVIEWED_FACT_NOT_REPRODUCED")
        fact = matching[0]
        _validate_grain(request, fact)
        if fact.source != report.source:
            raise SECDocumentEvidenceError("FACT_SOURCE_BYTES_DO_NOT_MATCH_REPORT")
        reviewed_facts.append(
            _make_source_fact(
                request=request,
                fact=fact,
                catalog=catalog,
                subject=subject,
                mode=mode,
                receipt_at=instance_receipt,
                verified_at=max(
                    fact_review.verified_at,
                    mapping_verified_at or fact_review.verified_at,
                ),
                attempt_id=str(plan.attempt_id),
                index_sha256=digests["requests/01-index/raw.bin"],
                review_sha256=review_digest,
                mapping_sha256=mapping_digest,
            )
        )
    if mode is SECDocumentMode.OPERATIONAL and mapping_verified_at is not None:
        # Source observation time must include independent security mapping.
        for item in reviewed_facts:
            if item.source_fact.observed_at is not None and (
                item.source_fact.observed_at < mapping_verified_at
            ):
                raise SECDocumentEvidenceError("SECURITY_MAPPING_AFTER_OBSERVED_AT")
    return tuple(reviewed_facts)


@dataclass(frozen=True, slots=True)
class _ParsedFactReview:
    catalog_version: str
    catalog_id: str
    verified_at: datetime
    requests: tuple[SECFinancialFactRequest, ...]


def _verify_result_request_locators(
    acquisition: SECDocumentAcquisitionResult,
    root: Path,
    digests: dict[str, str],
) -> None:
    expected = (
        (
            1,
            "index",
            "requests/01-index/intent.json",
            "requests/01-index/raw.bin",
            "requests/01-index/receipt.json",
            "requests/01-index/terminal.json",
        ),
        (
            2,
            "instance",
            "requests/02-instance/intent.json",
            "requests/02-instance/raw.bin",
            "requests/02-instance/receipt.json",
            "requests/02-instance/terminal.json",
        ),
    )
    for observed, values in zip(acquisition.requests, expected, strict=True):
        ordinal, label, intent, raw, receipt, terminal = values
        if (
            observed.ordinal != ordinal
            or observed.label != label
            or Path(observed.intent_path) != root / intent
            or Path(observed.raw_path) != root / raw
            or Path(observed.receipt_path) != root / receipt
            or Path(observed.terminal_path) != root / terminal
            or observed.response_sha256 != digests[raw]
            or observed.response_length != (root / raw).stat().st_size
            or observed.complete is not True
            or observed.received_at is None
        ):
            raise SECDocumentEvidenceError("RESULT_REQUEST_LOCATOR_MISMATCH")


def _verify_request(
    plan: SECDocumentAcquisitionPlan,
    *,
    mode: str,
    ordinal: int,
    label: str,
    endpoint: str,
    intent: dict[str, object],
    raw: bytes,
    receipt: dict[str, object],
    terminal: dict[str, object],
    max_bytes: int,
    expected_total_response_bytes: int,
    manifest_digest: str,
) -> datetime:
    expected_accept = "text/html" if label == "index" else "application/xml"
    intent_keys = {
        "schema",
        "plan_id",
        "attempt_id",
        "mode",
        "ordinal",
        "label",
        "method",
        "endpoint",
        "accept_header",
        "accept_encoding",
        "user_agent_sha256",
        "request_parameters",
        "max_response_bytes",
        "total_time_limit_seconds",
        "request_timeout_seconds",
        "automatic_retry",
        "max_request_attempts_for_endpoint",
        "durable_intent_recorded_at",
    }
    if ordinal == 2:
        intent_keys.add("manifest_verification_sha256")
    if set(intent) != intent_keys or (
        intent.get("schema") != "arch152-pm2d-b1-a-sec-document-request-intent/v1"
        or intent.get("plan_id") != plan.plan_id
        or intent.get("attempt_id") != str(plan.attempt_id)
        or intent.get("mode") != mode
        or (
            ordinal == 2
            and intent.get("manifest_verification_sha256") != manifest_digest
        )
        or intent.get("ordinal") != ordinal
        or intent.get("label") != label
        or intent.get("method") != "GET"
        or intent.get("endpoint") != endpoint
        or intent.get("accept_header") != expected_accept
        or intent.get("accept_encoding") != "identity"
        or intent.get("user_agent_sha256")
        != hashlib.sha256(plan.user_agent.encode("utf-8")).hexdigest()
        or intent.get("request_parameters") != []
        or intent.get("max_response_bytes") != max_bytes
        or intent.get("request_timeout_seconds") != plan.request_timeout_seconds
        or intent.get("total_time_limit_seconds") != plan.total_time_limit_seconds
        or intent.get("automatic_retry") is not False
        or intent.get("max_request_attempts_for_endpoint") != 1
    ):
        raise SECDocumentEvidenceError(f"{label.upper()}_INTENT_BINDING_MISMATCH")
    intent_at = _parse_timestamp(intent.get("durable_intent_recorded_at"))
    actual_sha = hashlib.sha256(raw).hexdigest()
    receipt_keys = {
        "status_code",
        "final_url",
        "content_type",
        "content_encoding",
        "declared_content_length",
        "raw_sha256",
        "raw_length",
        "response_bytes_received",
        "body_complete",
        "received_at",
        "receipt_semantics",
    }
    allowed_content_types = (
        {"text/html", "application/xhtml+xml"}
        if label == "index"
        else {"application/xml", "text/xml"}
    )
    if set(receipt) != receipt_keys or (
        receipt.get("status_code") != 200
        or receipt.get("final_url") != endpoint
        or not isinstance(receipt.get("content_type"), str)
        or receipt["content_type"].split(";", 1)[0].strip().lower()
        not in allowed_content_types
        or receipt.get("content_encoding", "").strip().lower() not in {"", "identity"}
        or receipt.get("raw_sha256") != actual_sha
        or receipt.get("raw_length") != len(raw)
        or receipt.get("response_bytes_received") != len(raw)
        or receipt.get("body_complete") is not True
        or receipt.get("receipt_semantics")
        != "LOCAL_FIRST_RECEIPT_NOT_PUBLICATION_TIME"
        or not raw
        or len(raw) > max_bytes
    ):
        raise SECDocumentEvidenceError(f"{label.upper()}_RECEIPT_OR_BODY_MISMATCH")
    if receipt.get("declared_content_length") is not None and (
        not isinstance(receipt["declared_content_length"], str)
        or not receipt["declared_content_length"].isdigit()
        or int(receipt["declared_content_length"]) != len(raw)
    ):
        raise SECDocumentEvidenceError(f"{label.upper()}_DECLARED_LENGTH_MISMATCH")
    received_at = _parse_timestamp(receipt.get("received_at"))
    if received_at < intent_at:
        raise SECDocumentEvidenceError(f"{label.upper()}_RECEIPT_PRECEDES_INTENT")
    terminal_keys = {
        "schema",
        "plan_id",
        "attempt_id",
        "mode",
        "ordinal",
        "label",
        "status",
        "reason_code",
        "response_sha256",
        "response_length",
        "received_at",
        "response_complete",
        "manifest_verification_sha256",
        "counters",
        "automatic_retry",
    }
    expected_status = "MANIFEST_VERIFIED" if ordinal == 1 else "DOCUMENT_STORED"
    expected_reason = (
        "EXACT_INDEX_ROWS_VERIFIED_BEFORE_INSTANCE_INTENT"
        if ordinal == 1
        else "SEC_GENERATED_EXTRACTED_INSTANCE_CUSTODIED"
    )
    if set(terminal) != terminal_keys or (
        terminal.get("schema") != "arch152-pm2d-b1-a-sec-document-request-terminal/v1"
        or terminal.get("plan_id") != plan.plan_id
        or terminal.get("attempt_id") != str(plan.attempt_id)
        or terminal.get("mode") != mode
        or terminal.get("ordinal") != ordinal
        or terminal.get("label") != label
        or terminal.get("status") != expected_status
        or terminal.get("reason_code") != expected_reason
        or terminal.get("response_sha256") != actual_sha
        or terminal.get("response_length") != len(raw)
        or terminal.get("received_at") != receipt.get("received_at")
        or terminal.get("response_complete") is not True
        or terminal.get("automatic_retry") is not False
    ):
        raise SECDocumentEvidenceError(f"{label.upper()}_TERMINAL_BINDING_MISMATCH")
    expected_counters = {
        "provider_invocations": ordinal,
        "request_intents": ordinal,
        "response_documents": ordinal,
        "response_bytes": None,
        "response_bytes_received": None,
        "credential_reads": 0,
        "account_reads": 0,
        "ai_calls": 0,
        "broker_effects": 0,
        "production_mutations": 0,
        "source_facts_created": 0,
    }
    counters = terminal.get("counters")
    if not isinstance(counters, dict) or any(
        type(counters.get(name)) is not int or counters.get(name) != value
        for name, value in expected_counters.items()
        if value is not None
    ):
        raise SECDocumentEvidenceError(f"{label.upper()}_COUNTER_BOUNDARY_MISMATCH")
    if (
        type(counters.get("response_bytes")) is not int
        or counters["response_bytes"] != expected_total_response_bytes
        or type(counters.get("response_bytes_received")) is not int
        or counters["response_bytes_received"] != expected_total_response_bytes
    ):
        raise SECDocumentEvidenceError(f"{label.upper()}_BYTE_COUNTER_MISMATCH")
    return received_at


def _verify_root_terminal(
    record: dict[str, object],
    acquisition: SECDocumentAcquisitionResult,
    plan: SECDocumentAcquisitionPlan,
    digests: dict[str, str],
    *,
    index_raw: bytes,
    instance_raw: bytes,
    manifest_digest: str,
) -> None:
    required = {
        "schema",
        "plan_id",
        "attempt_id",
        "mode",
        "outcome",
        "reason_code",
        "source_head",
        "source_tree",
        "issuer_cik",
        "accession",
        "filing_form",
        "index_url",
        "original_document",
        "generated_instance",
        "manifest_verification_sha256",
        "requests",
        "counters",
        "source_fact_created",
        "public_availability_witness",
        "security_identity_witness",
        "automatic_retry",
    }
    if set(record) != required or (
        record.get("schema") != _ACQUISITION_SCHEMA
        or record.get("plan_id") != plan.plan_id
        or record.get("attempt_id") != str(plan.attempt_id)
        or record.get("mode") != acquisition.mode
        or record.get("outcome") != "DOCUMENTS_ACQUIRED_FOR_REVIEW"
        or record.get("reason_code")
        != "EXACT_INDEX_ROW_AND_SEC_GENERATED_INSTANCE_CUSTODIED"
        or record.get("source_head") != plan.expected_source_head
        or record.get("source_tree") != plan.expected_source_tree
        or record.get("issuer_cik") != plan.issuer_cik
        or record.get("accession") != plan.accession
        or record.get("filing_form") != plan.filing_form
        or record.get("index_url") != plan.index_url
        or record.get("manifest_verification_sha256") != manifest_digest
        or record.get("source_fact_created") is not False
        or record.get("public_availability_witness") != "UNPROVEN"
        or record.get("security_identity_witness") != "UNPROVEN"
        or record.get("automatic_retry") is not False
    ):
        raise SECDocumentEvidenceError("ROOT_TERMINAL_BINDING_MISMATCH")
    if record.get("original_document") != {
        "name": plan.original_document_name,
        "sequence": plan.original_document_sequence,
        "type": plan.original_document_type,
        "url": plan.original_document_url,
    }:
        raise SECDocumentEvidenceError("ROOT_TERMINAL_ORIGINAL_IDENTITY_MISMATCH")
    if record.get("generated_instance") != {
        "name": plan.instance_document_name,
        "sequence": plan.instance_document_sequence,
        "type": plan.instance_document_type,
        "url": plan.instance_document_url,
        "artifact_kind": "SEC_GENERATED_EXTRACTED_XBRL_INSTANCE",
    }:
        raise SECDocumentEvidenceError("ROOT_TERMINAL_INSTANCE_IDENTITY_MISMATCH")
    expected_requests = []
    for request, label, relative in zip(
        acquisition.requests,
        ("index", "instance"),
        ("requests/01-index", "requests/02-instance"),
        strict=True,
    ):
        expected_requests.append(
            {
                "ordinal": request.ordinal,
                "label": request.label,
                "intent_path": request.intent_path,
                "raw_path": request.raw_path,
                "receipt_path": request.receipt_path,
                "terminal_path": request.terminal_path,
                "response_sha256": request.response_sha256,
                "response_length": request.response_length,
                "received_at": request.received_at.isoformat(),
                "complete": True,
            }
        )
        if (
            request.label != label
            or request.response_sha256 != digests[f"{relative}/raw.bin"]
        ):
            raise SECDocumentEvidenceError("ROOT_TERMINAL_REQUEST_LIST_MISMATCH")
    if record.get("requests") != expected_requests:
        raise SECDocumentEvidenceError("ROOT_TERMINAL_REQUEST_LIST_MISMATCH")
    total_bytes = len(index_raw) + len(instance_raw)
    counters = record.get("counters")
    expected_counters = {
        "provider_invocations": 2,
        "request_intents": 2,
        "response_documents": 2,
        "response_bytes": total_bytes,
        "response_bytes_received": total_bytes,
        "credential_reads": 0,
        "account_reads": 0,
        "ai_calls": 0,
        "broker_effects": 0,
        "production_mutations": 0,
        "source_facts_created": 0,
    }
    if counters != expected_counters:
        raise SECDocumentEvidenceError("ROOT_TERMINAL_EFFECT_COUNTER_MISMATCH")
    result_counters = acquisition.counters
    for name, expected in expected_counters.items():
        if getattr(result_counters, name) != expected:
            raise SECDocumentEvidenceError("RESULT_COUNTERS_DIFFER_FROM_CUSTODY")


def _parse_fact_review(
    record: dict[str, object],
    *,
    expected_mode: SECDocumentMode,
    plan: SECDocumentAcquisitionPlan,
    catalog: ResearchCatalog,
    custodied_digests: dict[str, str],
    manifest_digest: str,
    mapping_digest: str | None,
) -> _ParsedFactReview:
    required = {
        "schema",
        "mode",
        "plan_id",
        "attempt_id",
        "catalog_version",
        "catalog_id",
        "catalog_entry_ids",
        "manifest_verification_sha256",
        "security_mapping_sha256",
        "verified_at",
        "custody_sha256",
        "facts",
    }
    if set(record) != required or (
        record.get("schema") != _FACTS_SCHEMA
        or record.get("mode") != expected_mode.value
        or record.get("plan_id") != plan.plan_id
        or record.get("attempt_id") != str(plan.attempt_id)
        or record.get("manifest_verification_sha256") != manifest_digest
        or record.get("security_mapping_sha256") != mapping_digest
        or record.get("custody_sha256") != custodied_digests
    ):
        raise SECDocumentEvidenceError("FACT_REVIEW_RECORD_BINDING_MISMATCH")
    catalog_version = record.get("catalog_version")
    catalog_id = record.get("catalog_id")
    if not isinstance(catalog_version, str) or not isinstance(catalog_id, str):
        raise SECDocumentEvidenceError("FACT_REVIEW_CATALOG_IDENTITY_INVALID")
    verified_at = _parse_timestamp(record.get("verified_at"))
    facts = record.get("facts")
    if not isinstance(facts, list) or not facts:
        raise SECDocumentEvidenceError("FACT_REVIEW_FACT_PLAN_MISSING")
    fact_keys = {
        "field",
        "namespace",
        "filing_form",
        "grain",
        "fiscal_year",
        "fiscal_year_start",
        "fiscal_quarter",
        "period_start",
        "period_end",
        "dimensions",
        "context_id",
        "fingerprint",
    }
    requests: list[SECFinancialFactRequest] = []
    for item in facts:
        if not isinstance(item, dict) or set(item) != fact_keys:
            raise SECDocumentEvidenceError("FACT_REVIEW_FACT_SHAPE_INVALID")
        try:
            dimensions = _parse_dimensions(item["dimensions"])
            request = SECFinancialFactRequest(
                field=SECFinancialField(item["field"]),
                namespace=item["namespace"],
                filing_form=item["filing_form"],
                grain=SECFinancialGrain(item["grain"]),
                fiscal_year=item["fiscal_year"],
                fiscal_year_start=_parse_date(item["fiscal_year_start"]),
                fiscal_quarter=item["fiscal_quarter"],
                period_start=(
                    None
                    if item["period_start"] is None
                    else _parse_date(item["period_start"])
                ),
                period_end=_parse_date(item["period_end"]),
                dimensions=dimensions,
                expected_context_id=item["context_id"],
                expected_fingerprint=item["fingerprint"],
            )
        except (TypeError, ValueError) as error:
            raise SECDocumentEvidenceError("FACT_REVIEW_FACT_INVALID") from error
        if (
            request.filing_form != plan.filing_form
            or request.period_end != plan.period_end
        ):
            raise SECDocumentEvidenceError("FACT_REVIEW_OUTSIDE_FILING_PERIOD")
        requests.append(request)
    if len({(item.catalog_key, item.expected_fingerprint) for item in requests}) != len(
        requests
    ):
        raise SECDocumentEvidenceError("FACT_REVIEW_DUPLICATE_FACT_REQUEST")
    namespaces = {item.namespace for item in requests}
    if len(namespaces) != 1:
        raise SECDocumentEvidenceError("MIXED_TAXONOMIES_IN_ONE_INSTANCE_REVIEW")
    entries = sec_document_catalog_entries(
        catalog_version, tuple(requests), mode=expected_mode
    )
    entry_by_key = {item.key: item for item in entries}
    registered = tuple(catalog.lookup(item.key, item.version) for item in entries)
    if registered != entries:
        raise SECDocumentEvidenceError("REVIEWED_RAW_CATALOG_ENTRIES_MISMATCH")
    catalog_entry_ids = record.get("catalog_entry_ids")
    expected_entry_ids = {
        key: str(entry.entry_id) for key, entry in entry_by_key.items()
    }
    if catalog_entry_ids != expected_entry_ids:
        raise SECDocumentEvidenceError("FACT_REVIEW_CATALOG_ENTRY_BINDING_MISMATCH")
    return _ParsedFactReview(
        catalog_version,
        catalog_id,
        verified_at,
        tuple(requests),
    )


def _parse_security_mapping(
    record: dict[str, object], expected_cik: str
) -> tuple[EvidenceSubject, datetime]:
    required = {
        "schema",
        "issuer_cik",
        "symbol",
        "security_id",
        "share_class",
        "verified_at",
    }
    if set(record) != required or (
        record.get("schema") != _MAPPING_SCHEMA
        or record.get("issuer_cik") != expected_cik
    ):
        raise SECDocumentEvidenceError("SECURITY_MAPPING_RECORD_BINDING_MISMATCH")
    symbol = record.get("symbol")
    security_id = record.get("security_id")
    share_class = record.get("share_class")
    if any(
        not isinstance(item, str) or not item.strip()
        for item in (symbol, security_id, share_class)
    ):
        raise SECDocumentEvidenceError("SECURITY_MAPPING_FIELDS_INVALID")
    try:
        subject = EvidenceSubject(
            symbol=Symbol(symbol),
            issuer_id=f"CIK:{expected_cik}",
            security_id=security_id,
            share_class=share_class,
        )
        verified_at = _parse_timestamp(record.get("verified_at"))
    except (TypeError, ValueError) as error:
        raise SECDocumentEvidenceError("SECURITY_MAPPING_RECORD_INVALID") from error
    return subject, verified_at


def _parse_dimensions(
    value: object,
) -> tuple[tuple[tuple[str, str], tuple[str, str]], ...]:
    if not isinstance(value, list):
        raise ValueError("dimensions must be a JSON array")
    result: list[tuple[tuple[str, str], tuple[str, str]]] = []
    for item in value:
        if not isinstance(item, dict) or set(item) != {"axis", "member"}:
            raise ValueError("dimension must contain exact axis and member QNames")
        axis = item["axis"]
        member = item["member"]
        if (
            not isinstance(axis, list)
            or len(axis) != 2
            or not all(isinstance(part, str) and part for part in axis)
            or not isinstance(member, list)
            or len(member) != 2
            or not all(isinstance(part, str) and part for part in member)
        ):
            raise ValueError("dimension QNames must be two nonblank strings")
        result.append(((axis[0], axis[1]), (member[0], member[1])))
    return tuple(result)


def _parse_date(value: object) -> date:
    if not isinstance(value, str):
        raise ValueError("date must be ISO text")
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("date must use canonical ISO format")
    return parsed


def _parse_timestamp(value: object) -> datetime:
    if not isinstance(value, str):
        raise SECDocumentEvidenceError("TRUSTED_TIMESTAMP_MISSING")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return normalize_utc(parsed, "trusted_timestamp")
    except (TypeError, ValueError) as error:
        raise SECDocumentEvidenceError("TRUSTED_TIMESTAMP_INVALID") from error


def _read_anchored_json(
    anchor: SECTrustedRecordAnchor, attempt_root: Path
) -> tuple[dict[str, object], str]:
    candidate = anchor.record_path
    if not candidate.is_absolute():
        raise SECDocumentEvidenceError("TRUST_ANCHOR_PATH_MUST_BE_ABSOLUTE")
    _reject_reparse_path(candidate)
    try:
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(attempt_root)
    except ValueError:
        pass
    except OSError:
        raise SECDocumentEvidenceError("TRUSTED_RECORD_MISSING") from None
    else:
        raise SECDocumentEvidenceError("TRUST_ANCHOR_MUST_BE_OUTSIDE_CUSTODY")
    if not candidate.is_file():
        raise SECDocumentEvidenceError("TRUSTED_RECORD_NOT_A_FILE")
    raw = candidate.read_bytes()
    if not raw or len(raw) > 128_000:
        raise SECDocumentEvidenceError("TRUSTED_RECORD_SIZE_INVALID")
    digest = hashlib.sha256(raw).hexdigest()
    if digest != anchor.expected_sha256:
        raise SECDocumentEvidenceError("TRUSTED_RECORD_DIGEST_MISMATCH")
    return _json_record(raw, "TRUSTED_RECORD_JSON_INVALID"), digest


def _json_record(raw: bytes, error_code: str) -> dict[str, object]:
    try:
        value = json.loads(
            raw.decode("utf-8", errors="strict"),
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeError, ValueError, json.JSONDecodeError) as error:
        raise SECDocumentEvidenceError(error_code) from error
    if not isinstance(value, dict):
        raise SECDocumentEvidenceError(error_code)
    return value


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> object:
    raise ValueError(f"unsupported JSON constant: {value}")


def _bundle_files(root: Path) -> set[str]:
    result: set[str] = set()
    for path in root.rglob("*"):
        _reject_reparse_path(path)
        if path.is_file():
            result.add(path.relative_to(root).as_posix())
    return result


def _read_bundle_file(root: Path, relative: str, *, limit: int) -> bytes:
    if Path(relative).is_absolute() or ".." in Path(relative).parts:
        raise SECDocumentEvidenceError("CUSTODY_PATH_INVALID")
    candidate = root / Path(relative)
    _reject_reparse_path(candidate)
    try:
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(root)
    except (OSError, ValueError):
        raise SECDocumentEvidenceError("CUSTODY_FILE_MISSING_OR_ESCAPED") from None
    if not candidate.is_file():
        raise SECDocumentEvidenceError("CUSTODY_FILE_NOT_REGULAR")
    raw = candidate.read_bytes()
    if len(raw) > limit:
        raise SECDocumentEvidenceError("CUSTODY_FILE_SIZE_LIMIT")
    return raw


def _reject_reparse_path(target: Path) -> None:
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
            raise SECDocumentEvidenceError("REPARSE_POINT_IN_EVIDENCE_PATH")


__all__ = [
    "SECFinancialFactRequest",
    "SECFinancialGrain",
    "SECAdmittedDocumentSnapshot",
    "SECDocumentEvidenceError",
    "SECDocumentMode",
    "SECDocumentTrustAnchors",
    "SECTrustedRecordAnchor",
    "SECVerifiedDocumentFact",
    "admit_sec_document_snapshot",
    "sec_document_fact_fingerprint",
    "sec_document_catalog_entries",
]
